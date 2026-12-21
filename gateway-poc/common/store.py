"""Local trace store shared by the five loopback services."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def db_path():
    return Path(os.environ.get("POC_DB") or ROOT / "var" / "poc.sqlite3").resolve()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@contextmanager
def connection(*, claim=False):
    db = sqlite3.connect(db_path(), timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if claim:
            db.execute("BEGIN IMMEDIATE")
        with db:
            yield db
    finally:
        db.close()


def init_db():
    path = db_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connection() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS profiles (
          id TEXT PRIMARY KEY, created_at TEXT NOT NULL, definition TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS runs (
          id TEXT PRIMARY KEY, source TEXT NOT NULL, case_id TEXT NOT NULL,
          job_id TEXT REFERENCES jobs(id), rep INTEGER NOT NULL, config TEXT NOT NULL,
          plan TEXT NOT NULL, history TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
          created_at TEXT NOT NULL, error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS queued ON runs(status,source);
        CREATE INDEX IF NOT EXISTS jobs_runs ON runs(job_id);
        CREATE TABLE IF NOT EXISTS turns (
          run_id TEXT NOT NULL REFERENCES runs(id), turn INTEGER NOT NULL,
          prompt TEXT NOT NULL, phase TEXT NOT NULL, expected_tools TEXT NOT NULL,
          reply TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
          observed_tools TEXT NOT NULL DEFAULT '[]', attempted_tools TEXT NOT NULL DEFAULT '[]',
          unexpected_tools TEXT NOT NULL DEFAULT '[]', missing_tools TEXT NOT NULL DEFAULT '[]',
          failed_calls INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(run_id,turn)
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, turn INTEGER NOT NULL,
          at TEXT NOT NULL, layer TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS trace_turn ON events(run_id,turn,id);
        """)
        # Older runs keep their event formats and unknown historical states stay NULL.
        db.execute("BEGIN IMMEDIATE")
        existing = {row["name"] for row in db.execute("PRAGMA table_info(turns)")}
        for col in ("when_offers", "skip_reason", "allowed_tools_by_state", "state_violations","unexpected_http_calls","when_state", "expected_state_before", "expected_state_after", "expected_state_path",
                    "state_before", "state_after", "state_path", "state_match"):
            if col not in existing:
                typ = "INTEGER" if col in {"state_match", "unexpected_http_calls", "when_offers"} else "TEXT"
                db.execute(f"ALTER TABLE turns ADD COLUMN {col} {typ}")
    path.chmod(0o600)


def record(run_id: str, turn: int, layer: str, kind: str, data: dict):
    with connection() as db:
        db.execute("INSERT INTO events(run_id,turn,at,layer,kind,data) VALUES (?,?,?,?,?,?)",
                   (run_id, turn, now(), layer, kind, dump(data)))
