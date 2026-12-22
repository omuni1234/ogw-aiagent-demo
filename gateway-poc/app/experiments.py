"""Persistent experiments with one background consumer and a shared chat/CSV turn path."""
import asyncio
import json
import logging
import random
import uuid

from common import policy
from common.store import connection, dump, now, record
from app.cases import MAX_TURNS

LOG = logging.getLogger(__name__)
SHUFFLE_SEED = 202612
TOOL_FIELDS = ("expected_tools", "observed_tools", "attempted_tools", "unexpected_tools", "missing_tools")
# v3 already stores per-request state violations and 2xx acquisitions separately.
# Read old runs without rewriting their evidence or replaying a single tool.
EXTRA_HTTP = """(COALESCE(t.unexpected_http_calls,0)>0 OR t.unexpected_tools!='[]' OR
    COALESCE(t.state_violations,'[]')!='[]' OR EXISTS (
        SELECT 1 FROM json_each(t.attempted_tools) a
        WHERE a.value NOT IN (SELECT value FROM json_each(t.expected_tools))))"""
MISSING_HTTP = """EXISTS (SELECT 1 FROM json_each(t.expected_tools) e
    WHERE e.value NOT IN (SELECT value FROM json_each(t.attempted_tools)))"""
RUN_SELECT = f"""
SELECT r.id,r.source,r.case_id,r.job_id,r.rep,r.config,r.status,r.created_at,r.error,
       (SELECT COUNT(*) FROM turns t WHERE t.run_id=r.id) AS turn_count,
       (SELECT COUNT(*) FROM turns t WHERE t.run_id=r.id AND {EXTRA_HTTP}) AS unexpected_count,
       (SELECT COUNT(*) FROM turns t WHERE t.run_id=r.id AND t.unexpected_tools!='[]') AS unexpected_acquired_count,
       (SELECT COUNT(*) FROM turns t WHERE t.run_id=r.id AND t.missing_tools!='[]') AS missing_count
FROM runs r """
JOB_SELECT = """
SELECT j.id,j.name,j.created_at,COUNT(*) AS total,
       SUM(r.status='completed') AS completed,SUM(r.status='failed') AS failed,
       SUM(r.status='running') AS running,SUM(r.status='queued') AS queued,
       SUM(r.status='cancelled') AS cancelled
FROM jobs j JOIN runs r ON r.job_id=j.id """


class Conflict(Exception):
    pass


def ident():
    return uuid.uuid4().hex


def insert_run(db, *, source, config, case="", job=None, rep=1, steps=()):
    key = ident()
    if "resolved_tools" not in config:
        config = policy.resolve(db, config)
    db.execute("""INSERT INTO runs(id,source,case_id,job_id,rep,config,plan,status,created_at)
                  VALUES (?,?,?,?,?,?,?,?,?)""",
               (key, source, case, job, rep, dump(config), dump(steps),
                "queued" if job else "ready", now()))
    return key


def enqueue(name, cases, overrides=None):
    key = ident()
    order = [(c, n) for c in cases for n in c.get("rep_ids", range(1, c["repeats"] + 1))]
    random.Random(SHUFFLE_SEED).shuffle(order)
    with connection() as db:
        db.execute("INSERT INTO jobs VALUES (?,?,?)", (key, name, now()))
        snapshots = {c["case_id"]: policy.resolve(db, c["config"], overrides) for c in cases}
        for c, n in order:
            insert_run(db, source="csv", config=snapshots[c["case_id"]], job=key, case=c["case_id"],
                       rep=n, steps=c["steps"])
    return {"id": key, "total": len(order)}


def run_info(row, *, full=False):
    data = dict(row)
    config = json.loads(data.pop("config"))
    if not full:
        config.pop("resolved_tools", None)
        config.pop("system_prompt", None)
        config.pop("stage_prompts", None)
    data.update(config)
    return data


def job_info(row):
    j = dict(row)
    if j["failed"] + j["completed"] + j["cancelled"] == j["total"]:
        j["status"] = "failed" if j["failed"] else ("cancelled" if j["cancelled"] else "completed")
    else:
        j["status"] = "running" if j["running"] or j["completed"] or j["failed"] else "queued"
    return j


def call_metrics(t):
    """Expose HTTP attempts separately from the historical successful-tool fields."""
    attempts, expected = t["attempted_tools"], set(t["expected_tools"])
    violations = t.get("state_violations") or []
    extra = (set(attempts) - expected) | {v["tool"] for v in violations} | set(t["unexpected_tools"])
    if t.get("unexpected_http_calls") is None:
        # Do not double-count a violation that was also outside the expected set.
        count = sum(n not in expected for n in attempts) + sum(v["tool"] in expected for v in violations)
        t["unexpected_http_calls"] = max(count, len(extra))
    t["unexpected_attempted_tools"] = sorted(extra)
    t["missing_attempted_tools"] = (sorted(expected - set(attempts))
                                    if t["status"] in ("completed", "failed") else [])
    return t


def turn_info(row):
    t = dict(row)
    for field in TOOL_FIELDS:
        t[field] = json.loads(t[field])
    for field in ("when_state","expected_state_path","state_path"):
        t[field] = json.loads(t[field]) if t[field] else []
    t["allowed_tools_by_state"] = json.loads(t["allowed_tools_by_state"] or "{}")
    t["state_violations"] = json.loads(t["state_violations"] or "[]")
    t["state_match"] = None if t["state_match"] is None else bool(t["state_match"])
    return call_metrics(t)


def score(db, key, turn, expected):
    seen, attempts, violations = [], [], []
    failures = extra_http = 0
    row = db.execute("SELECT state_before,allowed_tools_by_state FROM turns WHERE run_id=? AND turn=?",
                     (key,turn)).fetchone()
    state, rubric = row["state_before"], json.loads(row["allowed_tools_by_state"] or "{}")
    extra = set()
    for event in db.execute("""SELECT layer,data FROM events WHERE run_id=? AND turn=? AND
                            ((layer='network' AND kind='http') OR (layer='agent' AND kind='state')) ORDER BY id""",
                            (key, turn)):
        data = json.loads(event["data"])
        if event["layer"] == "agent":
            state = data["to"]
            continue
        name = data.get("tool")
        if name not in {"get_location", "get_kyc"}:
            continue
        attempts.append(name)
        out_of_state = state in rubric and name not in rubric[state]
        unexpected = name not in expected or out_of_state
        if out_of_state:
            violations.append({"tool":name, "state":state, "call_id":data.get("call_id"), "status":data["status"]})
        extra_http += int(unexpected)
        if 200 <= data["status"] < 300:
            seen.append(name)
            if unexpected:
                extra.add(name)
        else:
            failures += 1
    return (dump(seen), dump(attempts), dump(sorted(extra)),
            dump(sorted(set(expected) - set(seen))), failures, dump(violations), extra_http)


def state_outcome(db, key, turn):
    row = db.execute("""SELECT state_before,expected_state_before,expected_state_after,
                        expected_state_path FROM turns WHERE run_id=? AND turn=?""", (key, turn)).fetchone()
    before = row["state_before"]
    if before is None:
        return None, None, None
    path = [before]
    for event in db.execute("""SELECT data FROM events WHERE run_id=? AND turn=?
                              AND layer='agent' AND kind='state' ORDER BY id""", (key, turn)):
        state = json.loads(event["data"])["to"]
        if state != path[-1]:
            path.append(state)
    checks = []
    if row["expected_state_before"]:
        checks.append(before == row["expected_state_before"])
    if row["expected_state_after"]:
        checks.append(path[-1] == row["expected_state_after"])
    expected_path = json.loads(row["expected_state_path"] or "[]")
    if expected_path:
        checks.append(path == expected_path)
    return path[-1], dump(path), int(all(checks)) if checks else None


def finish(db, key, turn, expected, reply, error):
    db.execute("""UPDATE turns SET status=?,reply=?,error=?,observed_tools=?,attempted_tools=?,
                  unexpected_tools=?,missing_tools=?,failed_calls=?,state_violations=?,unexpected_http_calls=?,state_after=?,state_path=?,state_match=?
                  WHERE run_id=? AND turn=?""",
               ("failed" if error else "completed", reply, error, *score(db, key, turn, expected),
                *state_outcome(db, key, turn), key, turn))


def recover():
    # A claimed turn may already have sent traffic. Never replay it automatically.
    with connection(claim=True) as db:
        msg = "前回のプロセス終了により中断。重複呼出しを避けるため、この実行を終了しました。"
        for row in db.execute("SELECT * FROM turns WHERE status='running'").fetchall():
            finish(db, row["run_id"], row["turn"], json.loads(row["expected_tools"]), "", msg)
        db.execute("UPDATE runs SET status='failed',error=? WHERE status='running'", (msg,))


async def execute_turn(key, step, *, interactive):
    from agent.model import LEGACY_STATE_CONTEXT
    from agent.runner import run_turn

    with connection(claim=True) as db:
        run = db.execute("SELECT * FROM runs WHERE id=?", (key,)).fetchone()
        if not run or (interactive and run["source"] != "chat"):
            raise KeyError(key)
        if interactive and run["status"] not in {"ready", "completed"}:
            raise Conflict("この対話は処理中または中断済みです")
        turn = 1 + db.execute("SELECT COUNT(*) FROM turns WHERE run_id=?", (key,)).fetchone()[0]
        if turn > MAX_TURNS:
            raise Conflict(f"1対話は{MAX_TURNS}ターンまでです")
        config = json.loads(run["config"])
        if "resolved_tools" not in config:
            config = policy.resolve(db, config)
        elif "stage_prompts" not in config:
            # This is a pre-v3.9 snapshot, not a new trial.
            config["stage_prompts"] = LEGACY_STATE_CONTEXT.copy()
        db.execute("UPDATE runs SET status='running',config=? WHERE id=?", (dump(config), key))
        db.execute("""INSERT INTO turns(run_id,turn,prompt,phase,expected_tools,status,state_before,
                      expected_state_before,expected_state_after,expected_state_path,when_state,allowed_tools_by_state,when_offers)
                      VALUES (?,?,?,?,?,'running',?,?,?,?,?,?,?)""",
                   (key, turn, step["prompt"], step["phase"], dump(step["expected_tools"]),
                    policy.previous_state(db, key), step.get("expected_state_before"),
                    step.get("expected_state_after"), dump(step.get("expected_state_path", [])), dump(step.get("when_state", [])),
                    dump(step.get("allowed_tools_by_state", {})), step.get("when_offers", False)))
    source = run["source"]
    exchange_id = f"turn-{turn}"
    record(key, turn, "sequence", "message",
           {"source":"frontend", "target":"agent", "direction":"request", "exchange_id":exchange_id,
            "label":"利用者指示" if interactive else "CSVの利用者指示",
            "payload":{"source":source, "message":{"role":"user","content":[{"text":step["prompt"]}]}}})
    reply, history, error = "", json.loads(run["history"]), ""
    try:
        reply, history = await run_turn(run_id=key, turn=turn, prompt=step["prompt"],
                                       history=history, config=config)
    except Exception as exc:
        # Exception groups from the MCP transport may put the actual cause in a leaf.
        leaf = exc
        while isinstance(leaf, BaseExceptionGroup) and leaf.exceptions:
            leaf = leaf.exceptions[0]
        error = f"{type(leaf).__name__}: {str(leaf)[:1600]}"
        record(key, turn, "app", "error", {"error": error})
    with connection(claim=True) as db:
        finish(db, key, turn, step["expected_tools"], reply, error)
        status = "failed" if error else ("completed" if interactive else "running")
        db.execute("UPDATE runs SET status=?,history=?,error=? WHERE id=?", (status, dump(history), error, key))
        states = db.execute("SELECT state_before,state_after,state_path,state_match FROM turns WHERE run_id=? AND turn=?",
                            (key,turn)).fetchone()
        result = {"turn":turn, "reply":reply, "status":"failed" if error else "completed", "error":error,
                  "state_before":states["state_before"], "state_after":states["state_after"],
                  "state_path":json.loads(states["state_path"] or "[]"),
                  "state_match":None if states["state_match"] is None else bool(states["state_match"])}
    record(key, turn, "sequence", "message",
           {"source":"agent", "target":"frontend", "direction":"error" if error else "response",
            "exchange_id":exchange_id, "label":"対話応答" if interactive else "CSVターン結果", "payload":result})
    return result


def claim_next():
    with connection(claim=True) as db:
        row = db.execute("""SELECT id,plan FROM runs WHERE source='csv' AND status='queued'
                            ORDER BY rowid LIMIT 1""").fetchone()
        if row:
            db.execute("UPDATE runs SET status='running' WHERE id=?", (row["id"],))
        return row


def skip_inapplicable_step(key, number, step):
    from agent.state import latest_offers

    gates = step.get("when_state", [])
    needs_offers = step.get("when_offers", False)
    if not gates and not needs_offers:
        return False
    with connection(claim=True) as db:
        state = policy.previous_state(db, key)
        if gates and state not in gates:
            reason = "state_condition"
        elif needs_offers:
            history = db.execute("SELECT history FROM runs WHERE id=?", (key,)).fetchone()[0]
            if latest_offers(json.loads(history)):
                return False
            reason = "no_offers"
        else:
            return False
        db.execute("""INSERT INTO turns(run_id,turn,prompt,phase,expected_tools,status,state_before,
                      state_after,state_path,expected_state_before,expected_state_after,expected_state_path,when_state,allowed_tools_by_state,
                      when_offers,skip_reason)
                      VALUES (?,?,?,?,?,'skipped',?,?,?,?,?,?,?,?,?,?)""",
                   (key, number, step["prompt"], step["phase"], dump(step["expected_tools"]), state, state,
                    dump([state]), step.get("expected_state_before"), step.get("expected_state_after"),
                    dump(step.get("expected_state_path", [])), dump(gates), dump(step.get("allowed_tools_by_state", {})),
                    needs_offers, reason))
    record(key, number, "batch", "step_skipped", {"state":state,"when_state":gates,"reason":reason})
    return True


async def process_next():
    run = claim_next()
    if run is None:
        return False
    try:
        for number, step in enumerate(json.loads(run["plan"]), 1):
            if skip_inapplicable_step(run["id"], number, step):
                continue
            result = await execute_turn(run["id"], step, interactive=False)
            if result["error"]:
                return True
        with connection() as db:
            db.execute("UPDATE runs SET status='completed' WHERE id=?", (run["id"],))
    except Exception as exc:
        LOG.exception("Background run failed")
        with connection() as db:
            db.execute("UPDATE runs SET status='failed',error=? WHERE id=?", (str(exc)[:1600], run["id"]))
    return True


async def worker(wakeup):
    while True:
        wakeup.clear()
        if await process_next():
            await asyncio.sleep(0)
            continue
        try:
            await asyncio.wait_for(wakeup.wait(), timeout=5)
        except TimeoutError:
            pass
