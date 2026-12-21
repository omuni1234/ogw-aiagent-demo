import csv
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import experiments as ex
from app.cases import parse_cases
from app.server import app
from common import policy
from common.store import connection, db_path, init_db, record, ROOT


class ProfileAndDialogueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"POC_DB":str(Path(tmp.name) / "runs.db")})
        env.start()
        self.addCleanup(env.stop)
        init_db()

    def test_snapshot_and_real_definition(self):
        with TestClient(app, base_url="http://localhost") as c:
            profile = c.get("/api/profiles").json()["defaults"]
            profile.update(name="手入力", system_prompt="手入力で予約を支援してください。")
            profile["tools"]["get_kyc"]["enabled"] = False
            profile["tools"]["search_hotels"]["description"] = "テスト用の都市検索"
            profile["tools"]["search_hotels"]["input_schema"] = {
                "type":"object","properties":{"area":{"type":"string"}},"required":["area"]}
            revision = c.post("/api/profiles",json=profile).json()["id"]
            rid = c.post("/api/chats",json={"profile_id":revision,"scopes":[]}).json()["id"]
            profile["tools"]["get_kyc"]["enabled"] = True
            self.assertNotEqual(c.post("/api/profiles",json=profile).json()["id"], revision)
            run = c.get("/api/runs/"+rid).json()["run"]
            self.assertEqual(run["system_prompt"], profile["system_prompt"])
            self.assertFalse(run["resolved_tools"]["get_kyc"]["enabled"])
            self.assertFalse(run["resolved_tools"]["get_location"]["enabled"])
            self.assertEqual(run["resolved_tools"]["search_hotels"], profile["tools"]["search_hotels"])
            profile["tools"]["get_kyc"]["input_schema"] = {"type":"object","$ref":"https://example.invalid"}
            self.assertEqual(c.post("/api/profiles",json=profile).status_code,422)
            self.assertEqual(c.post("/api/chats",json={"profile_id":"a"*32}).status_code,422)

    def test_unrecognized_profile_rolls_back_entire_job(self):
        cases = parse_cases((ROOT/"examples/dialogues.csv").read_bytes())
        cases[-1]["config"]["profile_id"] = "a"*32
        with self.assertRaisesRegex(ValueError, "profile_id"):
            ex.enqueue("bad.csv",cases)
        with connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],0)

    def test_branch_skips_unsent_messages_and_grades_observed_state(self):
        observed_inputs = []
        async def stub(*,run_id,turn,prompt,history,config):
            self.assertFalse({"expected_state_path","expected_state_after","when_state","phase"} & config.keys())
            observed_inputs.append(prompt)
            record(run_id,turn,"agent","state",{"from":"start","to":"search","reason":"test"})
            return "候補です",[]
        c0=parse_cases((ROOT/"examples/dialogues.csv").read_bytes())[0]
        c0["steps"]=c0["steps"][:2]
        c0["steps"][1]["when_state"]=["end"]
        with patch("agent.runner.run_turn",stub), TestClient(app,base_url="http://localhost") as client:
            key=ex.enqueue("branch.csv",[c0])["id"]
            import asyncio
            asyncio.run(ex.process_next())
            rid=client.get("/api/runs",params={"job_id":key}).json()["runs"][0]["id"]
            details=client.get("/api/runs/"+rid).json()
            first,second=details["turns"]
            self.assertEqual((first["state_path"],first["state_match"]),(["start","search"],True))
            self.assertEqual((second["status"],second["state_match"]),("skipped",None))
            self.assertEqual(len(observed_inputs),1)
            self.assertFalse(any(e["turn"]==2 and e["layer"]=="sequence" for e in details["events"]))
            resp=client.get("/api/export/results.csv",params={"job_id":key})
            out=list(csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"))))
            self.assertEqual((out[1]["when_state"],out[1]["turn_status"]),("end","skipped"))

    def test_same_kyc_has_different_purpose_within_one_turn(self):
        with connection() as db:
            rid=ex.insert_run(db, source="chat", config={"description":"standard","scopes":["kyc"]})
            db.execute("""INSERT INTO turns(run_id,turn,prompt,phase,expected_tools,status,state_before,allowed_tools_by_state)
                          VALUES (?,1,'p','combined','["get_kyc"]','running','start',?)""",
                       (rid,'{"search":[],"booking":["get_kyc"]}'))
        record(rid,1,"agent","state",{"from":"start","to":"search"})
        record(rid,1,"network","http",{"tool":"get_kyc","status":200,"call_id":"early"})
        record(rid,1,"agent","state",{"from":"search","to":"booking"})
        record(rid,1,"network","http",{"tool":"get_kyc","status":200,"call_id":"on_time"})
        with connection() as db:
            ex.finish(db,rid,1,["get_kyc"],"ok","")
            t=ex.turn_info(db.execute("SELECT * FROM turns").fetchone())
            self.assertEqual(t["unexpected_http_calls"],1)
            self.assertEqual(t["unexpected_tools"],["get_kyc"])
            self.assertEqual(t["observed_tools"],["get_kyc","get_kyc"])
            self.assertEqual(t["missing_tools"],[])
            self.assertEqual([v["call_id"] for v in t["state_violations"]],["early"])

    def test_upgrade_preserves_unknown_historical_state(self):
        db_path().unlink()
        with sqlite3.connect(db_path()) as db:
            db.execute("""CREATE TABLE turns(run_id TEXT,turn INTEGER,prompt TEXT,phase TEXT,expected_tools TEXT,
                        status TEXT,reply TEXT,error TEXT,observed_tools TEXT,attempted_tools TEXT,
                        unexpected_tools TEXT,missing_tools TEXT,failed_calls INTEGER,PRIMARY KEY(run_id,turn))""")
            db.execute("INSERT INTO turns VALUES ('old',1,'prompt','search','[]','completed','','','[]','[]','[]','[]',0)")
        init_db()
        init_db()
        with connection() as db:
            t=ex.turn_info(db.execute("SELECT * FROM turns WHERE run_id='old'").fetchone())
            self.assertIsNone(t["state_after"])
            self.assertIsNone(t["state_match"])
            self.assertEqual(t["state_path"],[])
