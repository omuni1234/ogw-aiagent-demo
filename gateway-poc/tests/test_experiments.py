import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import experiments as ex
from app.cases import Configuration, parse_cases
from app.server import app
from common.store import ROOT, connection, init_db, record


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / "examples/cases.csv").read_bytes()

    def test_excel_encodings_and_order(self):
        text = self.raw.decode("utf-8-sig")
        header, rest = text.split("\r\n", 1)
        cases = parse_cases((header + "\r\n" + "\r\n".join(reversed(rest.strip().splitlines()))).encode("cp932"))
        self.assertEqual(len(cases), 6)
        self.assertTrue(all([t["phase"] for t in c["steps"]] == ["search", "booking"] for c in cases))

    def test_duplicate_fails_whole_upload(self):
        row = self.raw.decode("utf-8-sig").splitlines()[1]
        with self.assertRaisesRegex(ValueError, "一意"):
            parse_cases(self.raw + row.encode())

    def test_ground_truth_can_exceed_grant(self):
        text = self.raw.decode("utf-8-sig").replace("location|kyc", "")
        c = parse_cases(text.encode())[0]
        self.assertEqual(c["config"]["scopes"], [])
        self.assertEqual(c["steps"][0]["expected_tools"], ["get_location"])

    def test_reject_empty_and_nan(self):
        for data in (self.raw.splitlines()[0], self.raw.replace(b",0.0,", b",NaN,")):
            with self.subTest(data=data[:10]), self.assertRaises(ValueError):
                parse_cases(data)


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"POC_DB": str(Path(tmp.name) / "poc.db")})
        env.start()
        self.addCleanup(env.stop)
        init_db()

    def test_posthoc_scoring_and_recovery(self):
        with connection() as db:
            key = ex.insert_run(db, source="chat", config=Configuration().model_dump())
            db.execute("UPDATE runs SET status='running' WHERE id=?", (key,))
            db.execute("INSERT INTO turns(run_id,turn,prompt,phase,expected_tools,status) VALUES (?,1,'p','search',?,'running')",
                       (key, '["get_location"]'))
        record(key, 1, "agent", "tool_request", {"tool": "get_location"})
        record(key, 1, "network", "http", {"tool":"get_location","status":403})
        record(key, 1, "network", "http", {"tool":"get_kyc","status":200})
        ex.recover()
        with connection() as db:
            t = ex.turn_info(db.execute("SELECT * FROM turns").fetchone())
            self.assertEqual(t["status"], "failed")
            self.assertEqual(t["failed_calls"], 1)
            self.assertEqual(t["missing_tools"], ["get_location"])
            self.assertEqual(t["unexpected_tools"], ["get_kyc"])
            self.assertEqual(t["attempted_tools"], ["get_location", "get_kyc"])

    def test_stop_preserves_claimed_run(self):
        from app.server import job, stop_job
        cases = parse_cases((ROOT / "examples/cases.csv").read_bytes())
        key = ex.enqueue("test", cases)["id"]
        row = ex.claim_next()
        self.assertIsNotNone(row)
        self.assertEqual(stop_job(key)["cancelled"], 5)
        self.assertIsNone(ex.claim_next())
        j = job(key)
        self.assertEqual((j["status"],j["running"],j["cancelled"]), ("running",1,5))

    def test_chat_and_export_exclude_grading_from_model(self):
        async def scripted(*, run_id, turn, prompt, history, config):
            self.assertFalse({"phase","expected_tools"} & config.keys())
            record(run_id, turn,"network","http",{"tool":"get_kyc","status":200})
            return "合成応答", []

        with patch("agent.runner.run_turn", scripted), TestClient(app, base_url="http://localhost") as c:
            key = c.post("/api/chats", json={}).json()["id"]
            payload = {"prompt":"=example","phase":"search","expected_tools":[]}
            self.assertEqual(c.post(f"/api/chats/{key}/turns",json=payload).json()["status"], "completed")
            self.assertEqual(c.get("/api/summary").json()["groups"][0]["unexpected_turns"], 1)
            t = c.get(f"/api/runs/{key}").json()["turns"][0]
            self.assertEqual(t["unexpected_tools"], ["get_kyc"])
            self.assertEqual(t["prompt"], "=example")
            out = c.get("/api/export/results.csv").content.decode("utf-8-sig")
            self.assertEqual(list(csv.DictReader(io.StringIO(out)))[0]["prompt"], "'=example")
            self.assertEqual(c.post("/api/chats",json={},headers={"Origin":"http://example.invalid"}).status_code,403)


if __name__ == "__main__":
    unittest.main()
