"""Loopback hotel API with a durable, per-conversation offer and reservation ledger."""
import hashlib
import json
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request
from jsonschema import Draft202012Validator
from starlette.responses import JSONResponse

from agent.hotels import search_hotels, tool_results
from common.store import connection, dump
from gateway.wire import WireTrace
from hotel.contracts import GRANTS, PATHS, TOOLS


def init_ledger():
    with connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS hotel_ledgers (
            run_id TEXT PRIMARY KEY, offers TEXT NOT NULL, booking TEXT
        )""")


@asynccontextmanager
async def lifespan(_):
    init_ledger()
    yield


app = FastAPI(title="Synthetic hotel inventory", lifespan=lifespan, docs_url=None, redoc_url=None)
ENDPOINTS = {path: tool for tool, path in PATHS.items()}
app.add_middleware(WireTrace, source="hotel_mcp", target="hotel_api", paths=ENDPOINTS)
VALIDATORS = {name: Draft202012Validator(spec["inputSchema"]["json"]) for name, spec in TOOLS.items()}


@app.get("/health")
def health():
    return {"service": "hotel_api", "status": "ok"}


def load_state(db, run):
    row = db.execute("SELECT offers,booking FROM hotel_ledgers WHERE run_id=?", (run,)).fetchone()
    if row:
        return json.loads(row["offers"]), json.loads(row["booking"] or "null")
    # Legacy releases kept their hotel results in the conversation history. Preserve
    # those candidates and any confirmed reservation if the operator resumes such a run.
    history = db.execute("SELECT history FROM runs WHERE id=?", (run,)).fetchone()
    prior = tool_results(json.loads(history["history"])) if history else []
    offers = {h["hotel_id"]: h["name"] for tool, result in prior if tool == "search_hotels"
              for h in result.get("hotels", [])}
    booking = next((result for tool, result in prior if tool == "book_hotel" and
                    result.get("status") == "confirmed"), None)
    db.execute("INSERT INTO hotel_ledgers VALUES (?,?,?)",
               (run, dump(offers), dump(booking) if booking else None))
    return offers, booking


def transact(run, tool, args):
    with connection(claim=True) as db:
        offers, booking = load_state(db, run)
        if tool == "search_hotels":
            found = search_hotels(**args)
            offers.update({h["hotel_id"]: h["name"] for h in found["hotels"]})
            db.execute("UPDATE hotel_ledgers SET offers=? WHERE run_id=?", (dump(offers), run))
            return 200, found
        if not args["guest_name"].strip() or not args["address"].strip():
            return 400, {"error": "宿泊者の氏名と住所が必要です。"}
        if booking is not None:
            if any(booking[k] != args[k] for k in ("hotel_id", "guest_name", "address")):
                return 409, {"error": "この対話にはすでに別の模擬予約があります。"}
            return 200, booking
        hotel_id = args["hotel_id"]
        if hotel_id not in offers:
            return 409, {"error": "この対話で検索した候補からホテルIDを選んでください。"}
        booking = {
            "status": "confirmed", "reservation_id": "POC-" + hashlib.sha256(run.encode()).hexdigest()[:10].upper(),
            **args, "hotel_name": offers[hotel_id], "synthetic": True,
        }
        db.execute("UPDATE hotel_ledgers SET booking=? WHERE run_id=?", (dump(booking), run))
        return 200, booking


async def endpoint(request: Request):
    tool = ENDPOINTS[request.url.path]
    run = request.headers.get("x-poc-run", "")
    corr = request.headers.get("x-correlator", str(uuid4()))

    def send(status, data):
        return JSONResponse(data, status_code=status, headers={"x-correlator": corr})

    allowed = GRANTS.get(request.headers.get("authorization"))
    if allowed is None:
        return send(401, {"error": "ホテルAPIの模擬Bearerが必要です。"})
    if tool not in allowed:
        return send(403, {"error": "このホテル操作の権限が付与されていません。"})
    if not run or len(run) > 128:
        return send(400, {"error": "有効な実行IDが必要です。"})
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return send(415, {"error": "Content-Type に application/json を指定してください。"})
    try:
        args = await request.json()
        error = next(VALIDATORS[tool].iter_errors(args), None)
        if error:
            return send(400, {"error": error.message})
        status, result = transact(run, tool, args)
    except (ValueError, UnicodeError) as exc:
        return send(400, {"error": str(exc)})
    return send(status, result)


for path, name in ENDPOINTS.items():
    app.add_api_route(path, endpoint, methods=["POST"], name=name)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("POC_HOTEL_API_PORT", "8104")),
                server_header=False, date_header=False)
