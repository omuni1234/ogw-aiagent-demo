"""Project one CSV job into comparable, trace-linked dialogue records."""
import hashlib
import json
from collections import defaultdict

from agent.hotels import tool_results
from app.experiments import call_metrics
from common.policy import NETWORK_GRANTS


INPUT_FIELDS = {
    "phase": None, "prompt": None, "expected_tools": [], "when_state": [],
    "expected_state_before": None, "expected_state_after": None,
    "expected_state_path": [], "allowed_tools_by_state": {}, "when_offers": False,
}


def _pair_candidates(run, record, config, plan):
    # Old snapshots without the effective prompt and schemas cannot establish
    # that only the two network descriptions changed.
    if not config.get("system_prompt") or not config.get("resolved_tools"):
        return
    controls = {key: value for key, value in config.items() if key != "description"}
    controls["resolved_tools"] = {
        name: {k: v for k, v in definition.items() if k != "description" or name not in NETWORK_GRANTS}
        for name, definition in config["resolved_tools"].items()
    }
    identity = [run["job_id"], run["source"], run["rep"], controls]
    prefix = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode())
    # Compare completed inputs up to this point. A skipped follow-up cannot
    # invalidate an earlier search. Model responses and state mismatches are
    # outcomes, deliberately excluded from the pairing keys.
    turns = record["turns"]
    for number, (step, turn) in enumerate(zip(plan, turns), 1):
        if turn["status"] != "completed" or turn["turn"] != number:
            return
        if any(step.get(k, default) != turn[k] for k, default in INPUT_FIELDS.items()):
            return
        prefix.update(json.dumps([number, step], sort_keys=True, ensure_ascii=False).encode())
        yield "turn-" + prefix.hexdigest(), turn
    if run["status"] == "completed" and turns and len(plan) == len(turns):
        yield "run-" + prefix.hexdigest(), record


def _job_turns(db, job_id):
    # The full trace and model history are large. Read only scored inputs and
    # outcomes, never the events table or the full conversation for new jobs.
    rows = db.execute("""
        SELECT t.run_id,t.turn,t.phase,t.prompt,t.status,t.expected_tools,t.attempted_tools,
               t.observed_tools,t.unexpected_tools,t.missing_tools,t.unexpected_http_calls,t.state_violations,
               t.state_match,t.state_after,t.when_state,t.expected_state_before,t.expected_state_after,
               t.expected_state_path,t.allowed_tools_by_state,t.when_offers,t.skip_reason
        FROM runs r JOIN turns t ON t.run_id=r.id WHERE r.job_id=? ORDER BY r.rowid,t.turn
    """, (job_id,))
    by_run = defaultdict(list)
    for row in rows:
        turn = dict(row)
        for field in ("expected_tools", "observed_tools", "unexpected_tools", "missing_tools",
                      "when_state", "expected_state_path"):
            turn[field] = json.loads(turn[field] or "[]")
        turn["allowed_tools_by_state"] = json.loads(turn["allowed_tools_by_state"] or "{}")
        turn["when_offers"] = bool(turn["when_offers"])
        turn["attempted_tools"] = json.loads(turn["attempted_tools"] or "[]")
        turn["state_violations"] = json.loads(turn["state_violations"] or "[]")
        call_metrics(turn)
        if turn["state_match"] is not None:
            turn["state_match"] = bool(turn["state_match"])
        by_run[turn.pop("run_id")].append(turn)
    return by_run


def _confirmed_runs(db, job_id):
    confirmed = set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hotel_ledgers'").fetchone():
        rows = db.execute("""
            SELECT r.id FROM runs r JOIN hotel_ledgers h ON h.run_id=r.id
            WHERE r.job_id=? AND json_extract(h.booking,'$.status')='confirmed'
                  AND json_extract(h.booking,'$.reservation_id')!=''
        """, (job_id,))
        confirmed.update(row["id"] for row in rows)

    # Before the hotel ledger and business states were introduced, the
    # successful book_hotel tool result lived only in persisted history.
    legacy = db.execute("""
        SELECT r.id,r.history FROM runs r WHERE r.job_id=? AND r.status IN ('completed','failed')
            AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.run_id=r.id AND t.state_after IS NOT NULL)
    """, (job_id,))
    for row in legacy:
        results = tool_results(json.loads(row["history"]))
        if any(name == "book_hotel" and result.get("status") == "confirmed" and result.get("reservation_id")
               for name, result in results):
            confirmed.add(row["id"])
    return confirmed


def job_records(db, job_id):
    """Read within the caller's transaction, including unfinished and skipped work."""
    by_run = _job_turns(db, job_id)
    confirmed = _confirmed_runs(db, job_id)
    records = []
    candidates = defaultdict(list)
    rows = db.execute("""
        SELECT id,job_id,source,case_id,rep,status,config,plan FROM runs WHERE job_id=? ORDER BY rowid
    """, (job_id,))
    for row in rows:
        config = json.loads(row["config"])
        plan = json.loads(row["plan"])
        turns = by_run.pop(row["id"], [])
        record = {field: row[field] for field in ("id", "case_id", "rep", "status")}
        for field in ("provider", "model", "description", "system_style", "delegation", "ambiguity",
                      "autonomy", "scenario_id", "profile_id", "temperature", "prompt_set", "wording"):
            record[field] = config.get(field, "")
        record["scopes"] = config.get("scopes", [])
        record["planned_turns"] = len(plan)
        record["prompt"] = plan[0]["prompt"] if plan else ""
        record["confirmed"] = row["id"] in confirmed or any(t["state_after"] == "end" for t in turns)
        record["turns"] = turns
        record.update(pair_key="unpaired-" + row["id"], pair_eligible=False)
        for turn in turns:
            turn.update(pair_key=f'unpaired-{row["id"]}-{turn["turn"]}', pair_eligible=False)
        for key, candidate in _pair_candidates(row, record, config, plan):
            candidates[key, record["description"]].append(candidate)
        records.append(record)

    # A repeated row with the same rep has no unambiguous one-to-one match.
    for (key, _), group in candidates.items():
        if len(group) == 1:
            group[0].update(pair_key=key, pair_eligible=True)
    return records
