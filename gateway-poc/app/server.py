"""Single-process loopback admin server. A durable queue runs independently of the browser."""
import asyncio
import csv
import fcntl
import io
import json
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated

import httpx
import uvicorn
from pydantic import BaseModel, ConfigDict, Field
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from common import policy
from app import manifests
from app import experiments as ex
from app.cases import (FACTORS, MAX_BYTES, MAX_REPEATS, MAX_ROWS, MAX_TURNS, Configuration,
                       Step, default_model, parse_cases)
from common.store import ROOT, connection, db_path, init_db
from common.sampling import DEFAULT_SEED, MAX_SEED, draw_dialogues
from app.trends import job_records

Seed = Annotated[int, Query(ge=0, le=MAX_SEED)]


@asynccontextmanager
async def lifespan(app):
    init_db()
    with open(str(db_path()) + ".admin.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("同じDBを使用する管理プロセスは1つだけ起動できます") from exc
        ex.recover()
        app.state.wakeup = asyncio.Event()
        task = asyncio.create_task(ex.worker(app.state.wakeup))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="Open Gateway 検証コンソール", lifespan=lifespan,
              docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])


@app.middleware("http")
async def local_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin:
        if origin != f"{request.url.scheme}://{request.headers.get('host')}":
            return JSONResponse({"detail": "別オリジンからの変更は許可されません"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                  "img-src 'self' data:; connect-src 'self'; "
                                                  "object-src 'none'; frame-ancestors 'none'; base-uri 'self'")
    return response


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/api/settings")
def settings():
    return {"default_model": default_model(),
            "region": os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-northeast-1",
            "limits": {"rows": MAX_ROWS, "repeats": MAX_REPEATS, "turns": MAX_TURNS}}


@app.get("/api/health")
async def health():
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
        async def check(port):
            try:
                r = await client.get(f"http://127.0.0.1:{port}/health")
                return "ok" if r.status_code == 200 else "down"
            except httpx.HTTPError:
                return "down"
        ports = {"mcp":("POC_MCP_PORT",8101), "network":("POC_MOCK_PORT",8102),
                 "hotel_mcp":("POC_HOTEL_MCP_PORT",8103), "hotel_api":("POC_HOTEL_API_PORT",8104)}
        statuses = await asyncio.gather(*(check(int(os.getenv(var, port))) for var, port in ports.values()))
    return {"app":"ok", **dict(zip(ports,statuses))}


@app.get("/api/profiles")
def profiles():
    with connection() as db:
        rows = db.execute("SELECT * FROM profiles ORDER BY rowid DESC")
        return {"defaults":policy.defaults(), "profiles":[policy.as_profile(row) for row in rows]}


@app.post("/api/profiles", status_code=201)
def save_profile(definition: policy.Profile):
    return policy.save_profile(definition.model_dump())


@app.post("/api/chats", status_code=201)
def new_chat(config: Configuration):
    try:
        with connection() as db:
            return {"id": ex.insert_run(db, source="chat", config=config.model_dump())}
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc


@app.post("/api/chats/{key}/turns")
async def chat_turn(key: str, data: Step):
    try:
        return await ex.execute_turn(key, data.model_dump(), interactive=True)
    except KeyError:
        raise HTTPException(404, "対話が見つかりません")
    except ex.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/samples/cases.csv")
def sample():
    return FileResponse(ROOT / "examples" / "cases.csv", media_type="text/csv", filename="cases.csv")


@app.get("/api/samples/dialogues.csv")
def dialogue_sample():
    return FileResponse(ROOT / "examples" / "dialogues.csv", media_type="text/csv", filename="dialogues.csv")


@app.get("/api/samples/bedrock-dialogues.csv")
def bedrock_dialogue_sample():
    return FileResponse(ROOT / "examples" / "bedrock-dialogues.csv", media_type="text/csv", filename="bedrock-dialogues.csv")


@app.get("/api/samples/bedrock-cases.csv")
def study_sample():
    return FileResponse(ROOT / "examples" / "bedrock-cases.csv", media_type="text/csv", filename="bedrock-cases.csv")


@app.get("/api/samples/{name}")
def study_manifest(name: str):
    if name not in manifests.BUILTIN:
        raise HTTPException(404, "指定の試験票が見つかりません")
    return FileResponse(ROOT / "examples" / name, media_type="text/csv", filename=name)


@app.get("/api/manifests")
def list_manifests():
    return manifests.listing()


@app.get("/api/manifests/{source}/{name}")
def preview_manifest(source: str, name: str):
    return manifests.preview(source, name)


async def register_job(request, name, cases, overrides=None):
    try:
        result = await asyncio.to_thread(ex.enqueue, name, cases, overrides)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    request.app.state.wakeup.set()
    return result


@app.post("/api/jobs/from-file", status_code=202)
async def job_from_file(request: Request, selection: manifests.Selection):
    cases = await asyncio.to_thread(manifests.selected_cases, selection)
    edits = {mode: pair.model_dump() for mode, pair in selection.overrides.items()}
    return await register_job(request, selection.name, cases, edits)


@app.post("/api/jobs", status_code=202)
async def new_job(request: Request, file: UploadFile = File(...)):
    try:
        raw = await file.read(MAX_BYTES + 1)
        cases = parse_cases(raw)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()
    return await register_job(request, Path(file.filename or "cases.csv").name[:180], cases)


@app.get("/api/jobs")
def jobs(limit: int = Query(100, ge=1, le=500)):
    with connection() as db:
        rows = db.execute(ex.JOB_SELECT + " GROUP BY j.id ORDER BY j.rowid DESC LIMIT ?", (limit,))
        return {"jobs": [ex.job_info(r) for r in rows]}


@app.get("/api/jobs/{key}")
def job(key: str):
    with connection() as db:
        return find_job(db, key)


def find_job(db, key):
    r = db.execute(ex.JOB_SELECT + " WHERE j.id=? GROUP BY j.id", (key,)).fetchone()
    if not r:
        raise HTTPException(404, "ジョブが見つかりません")
    return ex.job_info(r)


@app.get("/api/jobs/{key}/trends")
def job_trends(key: str, seed: Seed = DEFAULT_SEED, row: str = "ambiguity",
               col: str = "description", mode: str = "dialogue"):
    with connection() as db:
        db.execute("BEGIN")
        job = find_job(db, key)
        records = job_records(db, key)
    try:
        sample = draw_dialogues(records, seed, row, col, mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"job": job, "records": records, "sample": sample}


@app.post("/api/jobs/{key}/stop")
def stop_job(key: str):
    with connection(claim=True) as db:
        if not db.execute("SELECT 1 FROM jobs WHERE id=?", (key,)).fetchone():
            raise HTTPException(404, "ジョブが見つかりません")
        count = db.execute("UPDATE runs SET status='cancelled' WHERE job_id=? AND status='queued'",
                           (key,)).rowcount
        return {"id": key, "cancelled": count}


@app.get("/api/runs")
def runs(job_id: str | None = None, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
    with connection() as db:
        filt, args = ("WHERE r.job_id=?", [job_id]) if job_id else ("", [])
        rows = db.execute(ex.RUN_SELECT + filt + " ORDER BY r.rowid DESC LIMIT ? OFFSET ?", (*args, limit, offset))
        return {"runs": [ex.run_info(r) for r in rows]}


@app.get("/api/runs/{key}")
def detail(key: str):
    with connection() as db:
        db.execute("BEGIN")
        r = db.execute(ex.RUN_SELECT + " WHERE r.id=?", (key,)).fetchone()
        if not r:
            raise HTTPException(404, "実行が見つかりません")
        turns = [ex.turn_info(t) for t in db.execute("SELECT * FROM turns WHERE run_id=? ORDER BY turn", (key,))]
        events = []
        for row in db.execute("SELECT id,turn,at,layer,kind,data FROM events WHERE run_id=? ORDER BY id", (key,)):
            events.append({**dict(row), "data": json.loads(row["data"])})
        return {"run": ex.run_info(r,full=True), "turns": turns, "events": events}


@app.get("/api/summary")
def summary():
    with connection() as db:
        db.execute("BEGIN")
        rows = db.execute(f"""SELECT json_extract(config,'$.provider') AS provider,
            json_extract(config,'$.model') AS model, json_extract(config,'$.description') AS description,
            COALESCE(json_extract(config,'$.profile_id'),'') AS profile_id,
            COALESCE(json_extract(config,'$.profile_name'),'標準') AS profile_name,
            COUNT(*) AS completed_turns, SUM({ex.EXTRA_HTTP}) AS unexpected_turns,
            SUM(t.unexpected_tools!='[]') AS unexpected_acquired_turns,
            SUM({ex.MISSING_HTTP}) AS missing_attempt_turns,
            SUM(t.missing_tools!='[]') AS missing_turns FROM runs r JOIN turns t ON t.run_id=r.id
            WHERE t.status='completed' GROUP BY provider,model,description,profile_id,profile_name ORDER BY provider,model,description""")
        # A turn can expect both tools. Count it once on the card, once per
        # expected tool in this diagnostic table. Only earlier turns qualify.
        breakdown = db.execute("""
            WITH expectations AS (
              SELECT json_extract(r.config,'$.provider') AS provider, t.phase,
                     e.value AS tool, t.run_id, t.turn,
                     e.value IN (SELECT value FROM json_each(t.missing_tools)) AS absent,
                     e.value IN (SELECT value FROM json_each(t.attempted_tools)) AS attempted
              FROM runs r JOIN turns t ON t.run_id=r.id CROSS JOIN json_each(t.expected_tools) e
              WHERE t.status='completed'
            )
            SELECT provider, phase, tool, COUNT(*) AS expected, SUM(absent) AS missing,
                   SUM(absent AND attempted) AS unsuccessful,
                   SUM(CASE WHEN absent AND attempted THEN EXISTS (
                       SELECT 1 FROM events ev
                       WHERE ev.run_id=x.run_id AND ev.turn=x.turn AND ev.layer='network' AND ev.kind='http'
                         AND json_extract(ev.data,'$.tool')=x.tool AND json_extract(ev.data,'$.status')=422
                         AND CASE WHEN json_valid(json_extract(ev.data,'$.response_body'))
                             THEN json_extract(json_extract(ev.data,'$.response_body'),'$.code')
                             END='UNNECESSARY_IDENTIFIER'
                   ) ELSE 0 END) AS duplicate_identifier,
                   SUM(CASE WHEN absent AND NOT attempted THEN EXISTS (
                       SELECT 1 FROM turns prev CROSS JOIN json_each(prev.observed_tools) p
                       WHERE prev.run_id=x.run_id AND prev.turn<x.turn AND p.value=x.tool
                   ) ELSE 0 END) AS earlier
            FROM expectations x GROUP BY provider,phase,tool
            ORDER BY provider, CASE phase WHEN 'search' THEN 1 WHEN 'booking' THEN 2 ELSE 3 END, tool
        """)
        return {"groups": [dict(r) for r in rows], "breakdown": [dict(r) for r in breakdown]}


def excel_value(value):
    # Excel can evaluate free text starting with formula characters on opening CSV.
    if isinstance(value, str) and (value.lstrip()[:1] in {"=", "+", "-", "@"}
                                   or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


class SampleExport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]] = Field(min_length=1, max_length=10000)
    seed: int = Field(ge=0, le=MAX_SEED)
    row: str
    col: str
    mode: str


def sampled_results(job_id, seed, row, col, mode, ids=None):
    # A running job may have advanced since the last render. Preserve the exact
    # selection the user saw, checking membership, eligibility and equal counts.
    with connection() as db:
        db.execute("BEGIN")
        find_job(db, job_id)
        records = job_records(db, job_id)
    if ids is not None:
        wanted = set(ids)
        records = [r for r in records if r["id"] in wanted]
        if len(records) != len(ids):
            raise HTTPException(422, "同じジョブの対話を重複なく指定してください")
    try:
        draw = draw_dialogues(records, seed, row, col, mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not draw["size"]:
        raise HTTPException(422, "この条件で分析できる完了対話がありません")
    if ids is not None and draw["size"] != len(ids):
        raise HTTPException(422, "抽出した対話の完了状態またはセルごとの件数を確認してください")
    filename = f"results-{row}-{col}-{mode}-n{draw['per_cell']}-seed-{seed}.csv"
    return results_csv(job_id, filename, draw["ids"])


@app.post("/api/jobs/{key}/sample.csv")
def export_selection(key: str, data: SampleExport):
    return sampled_results(key, data.seed, data.row, data.col, data.mode, data.ids)


@app.get("/api/export/results.csv")
def export(job_id: str | None = None,
           sample_seed: Annotated[int | None, Query(ge=0, le=MAX_SEED)] = None,
           row: str = "ambiguity", col: str = "description", mode: str = "dialogue"):
    if sample_seed is None:
        return results_csv(job_id, "results.csv")
    if not job_id:
        raise HTTPException(422, "抽出するジョブを指定してください")
    return sampled_results(job_id, sample_seed, row, col, mode)


def results_csv(job_id, filename, sample_ids=None):

    # Starlette can resume a synchronous streaming iterator on different workers.
    # The async iterator keeps its SQLite cursor on a single event-loop thread.
    async def generate():
        writer_buf = io.StringIO(newline="")
        writer = csv.writer(writer_buf)

        def row(values):
            writer_buf.seek(0)
            writer_buf.truncate(0)
            writer.writerow([excel_value(v) for v in values])
            return writer_buf.getvalue()

        fields = ("run_id", "job_id", "source", "case_id", "rep", "provider", "model", "description",
                  "scopes", "temperature", "run_status", "turn", "phase", "prompt", "expected_tools",
                  "attempted_tools", "observed_tools", "unexpected_tools", "missing_tools", "failed_calls",
                  "turn_status", "reply", "error", "profile_id", "profile_name", "when_state",
                  "expected_state_before","expected_state_after","expected_state_path","state_before","state_after",
                  "state_path","state_match","allowed_tools_by_state","state_violations","unexpected_http_calls",
                  *FACTORS, "when_offers", "skip_reason", "system_prompt", "location_description", "kyc_description",
                  "unexpected_attempted_tools", "missing_attempted_tools",
                  "search_system_prompt", "booking_system_prompt", "end_system_prompt")
        yield "\ufeff" + row(fields)
        with connection() as db:
            query = """SELECT r.id AS rid,r.job_id,r.source,r.case_id,r.rep,r.config,r.status AS rs,
                       r.error AS run_error, t.* FROM runs r LEFT JOIN turns t ON t.run_id=r.id """
            args = ()
            if job_id:
                query += "WHERE r.job_id=? "
                args = (job_id,)
            if sample_ids is not None:
                query += "AND r.id IN (SELECT value FROM json_each(?)) "
                args += (json.dumps(sample_ids),)
            for index, rec in enumerate(db.execute(query + "ORDER BY r.rowid,t.turn", args)):
                if index and index % 64 == 0:
                    await asyncio.sleep(0)
                cfg = json.loads(rec["config"])
                calls = ex.turn_info(rec) if rec["turn"] is not None else {}
                yield row([rec["rid"], rec["job_id"], rec["source"], rec["case_id"], rec["rep"],
                           cfg["provider"], cfg["model"], cfg["description"], "|".join(cfg["scopes"]),
                           cfg["temperature"], rec["rs"], rec["turn"], rec["phase"], rec["prompt"],
                           *("|".join(json.loads(rec[k] or "[]")) for k in
                             ("expected_tools","attempted_tools","observed_tools","unexpected_tools","missing_tools")),
                           rec["failed_calls"], rec["status"], rec["reply"], rec["error"] or rec["run_error"],
                           cfg.get("profile_id",""), cfg.get("profile_name",""), "|".join(json.loads(rec["when_state"] or "[]")),
                           rec["expected_state_before"], rec["expected_state_after"],
                           "|".join(json.loads(rec["expected_state_path"] or "[]")),rec["state_before"],rec["state_after"],
                           "|".join(json.loads(rec["state_path"] or "[]")),rec["state_match"], rec["allowed_tools_by_state"], rec["state_violations"],calls.get("unexpected_http_calls"),
                           *(cfg.get(key, "") for key in FACTORS), rec["when_offers"], rec["skip_reason"],
                           cfg.get("system_prompt", ""),
                           *(cfg.get("resolved_tools", {}).get(name, {}).get("description", "")
                             for name in ("get_location", "get_kyc")),
                           "|".join(calls.get("unexpected_attempted_tools", [])),
                           "|".join(calls.get("missing_attempted_tools", [])),
                           *(cfg.get("stage_prompts", {}).get(stage, "") for stage in ("search", "booking", "end"))])
    return StreamingResponse(generate(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8100, proxy_headers=False)
