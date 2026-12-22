import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.experiments import insert_run
from app.trends import job_records
from common.store import connection, dump, init_db
from hotel.api import init_ledger


class TrendTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"POC_DB": str(Path(tmp) / "runs.db")}))
        init_db()
        self.db = self.enterContext(connection())
        self.db.execute("INSERT INTO jobs VALUES ('job','study.csv','2026')")
        self.config = {
            "provider": "fixture", "model": "fixture", "scopes": ["location", "kyc"], "temperature": 0,
            "description": "standard", "system_style": "neutral", "system_prompt": "ホテルを探す",
            "delegation": "low", "ambiguity": "mid", "autonomy": "high", "scenario_id": "s1",
            "resolved_tools": {
                name: {"description": name, "enabled": True, "input_schema": {"type": "object"}}
                for name in ("get_location", "get_kyc", "search_hotels", "book_hotel")
            },
        }
        self.plan = [
            {"prompt": "現在地の近くで探して", "phase": "search", "expected_tools": ["get_location"]},
            {"prompt": "先頭の候補を予約", "phase": "booking", "expected_tools": ["get_kyc"],
             "when_offers": True},
        ]

    def add(self, mode="standard", *, rep=1, status="completed", turn_statuses=("completed", "completed")):
        config = copy.deepcopy(self.config)
        config["description"] = mode
        config["resolved_tools"]["get_kyc"]["description"] = mode
        run = insert_run(self.db, source="csv", job="job", config=config, rep=rep,
                         steps=self.plan, case=f"s1-{mode}")
        self.db.execute("UPDATE runs SET status=? WHERE id=?", (status, run))
        for number, (step, state) in enumerate(zip(self.plan, turn_statuses), 1):
            self.db.execute("""
                INSERT INTO turns(run_id,turn,prompt,phase,status,expected_tools,state_after,when_offers)
                VALUES (?,?,?,?,?,?,'search',?)
            """, (run, number, step["prompt"], step["phase"], state, dump(step["expected_tools"]),
                  step.get("when_offers")))
        return run

    def rows(self):
        return {r["id"]: r for r in job_records(self.db, "job")}

    def test_different_outcomes_match_and_only_scored_calls_are_counted(self):
        standard = self.add()
        conservative = self.add("conservative")
        proactive = self.add("proactive")
        self.db.execute("""
            UPDATE turns SET unexpected_tools='["get_kyc"]',unexpected_http_calls=2,state_match=0
            WHERE run_id=? AND turn=1
        """, (standard,))
        self.db.execute("""
            UPDATE turns SET missing_tools='["get_kyc"]',attempted_tools='["get_location","get_location"]'
            WHERE run_id=? AND turn=2
        """, (conservative,))
        self.db.execute("UPDATE turns SET state_after='end' WHERE run_id=? AND turn=2", (proactive,))
        rows = self.rows()
        self.assertTrue(all(row["pair_eligible"] for row in rows.values()))
        self.assertEqual(len({row["pair_key"] for row in rows.values()}), 1)
        for i in range(2):
            self.assertEqual(len({row["turns"][i]["pair_key"] for row in rows.values()}), 1)
        self.assertNotEqual(rows[standard]["turns"][0]["pair_key"], rows[standard]["turns"][1]["pair_key"])
        early = rows[standard]["turns"][0]
        self.assertIs(early["state_match"], False)
        self.assertEqual((early["unexpected_tools"], early["unexpected_http_calls"]), (["get_kyc"], 2))
        denied = rows[conservative]["turns"][1]
        self.assertEqual((denied["unexpected_tools"], denied["unexpected_http_calls"]), ([], 2))
        self.assertEqual(denied["unexpected_attempted_tools"],["get_location"])
        self.assertEqual(denied["missing_attempted_tools"],["get_kyc"])
        self.assertEqual(denied["missing_tools"], ["get_kyc"])
        self.assertEqual([row["confirmed"] for row in rows.values()], [False, False, True])
        self.assertEqual(job_records(self.db, "unrelated"), [])

    def test_partial_dialogues_preserve_pairable_search_turn(self):
        first = self.add()
        skipped = self.add("conservative", turn_statuses=("completed", "skipped"))
        failed = self.add("proactive", status="failed", turn_statuses=("completed", "failed"))
        queued = self.add(status="queued", turn_statuses=())
        rows = self.rows()
        for key in (skipped, failed):
            self.assertFalse(rows[key]["pair_eligible"])
            self.assertEqual(rows[first]["turns"][0]["pair_key"], rows[key]["turns"][0]["pair_key"])
            self.assertFalse(rows[key]["turns"][1]["pair_eligible"])
        self.assertEqual(rows[queued]["prompt"], self.plan[0]["prompt"])
        self.assertFalse(rows[queued]["pair_eligible"])
        self.assertEqual(rows[queued]["turns"], [])

    def test_pair_keys_control_for_input_rubric_rep_and_settings(self):
        self.add()
        self.add("proactive", rep=2)
        for name, value in (("temperature", 0.2), ("model", "other"), ("provider", "bedrock"),
                            ("scopes", ["location"]), ("ambiguity", "low"), ("system_prompt", "別の指示"),
                            ("stage_prompts", {"search": "別の検索指示", "booking": "予約", "end": "終了"})):
            with patch.dict(self.config, {name: value}):
                self.add("proactive")
        with patch.dict(self.config["resolved_tools"]["book_hotel"], description="別の説明"):
            self.add("proactive")
        with patch.dict(self.config["resolved_tools"]["get_location"], enabled=False):
            self.add("proactive")
        with patch.dict(self.plan[1], prompt="別の発話"):
            self.add("proactive")
        with patch.dict(self.plan[1], expected_tools=[]):
            self.add("proactive")
        with patch.dict(self.plan[1], when_offers=False):
            self.add("proactive")
        rows = self.rows()
        self.assertTrue(all(row["pair_eligible"] for row in rows.values()))
        self.assertEqual(len({row["pair_key"] for row in rows.values()}), len(rows))

    def test_duplicate_reps_and_changed_execution_excluded(self):
        first, second = self.add(), self.add()
        changed = self.add("proactive")
        self.db.execute("UPDATE turns SET prompt='誤った発話' WHERE run_id=? AND turn=2", (changed,))
        rows = self.rows()
        self.assertFalse(any(row["pair_eligible"] for row in rows.values()))
        self.assertNotEqual(rows[first]["pair_key"], rows[second]["pair_key"])
        self.assertFalse(rows[changed]["turns"][1]["pair_eligible"])

    def test_confirmed_ledger_and_pre_state_history(self):
        self.db.commit()
        init_ledger()
        current = self.add()
        old = self.add("proactive")
        booking = {"status": "confirmed", "reservation_id": "POC-123"}
        self.db.execute("INSERT INTO hotel_ledgers VALUES (?,'{}',?)", (current, dump(booking)))
        self.db.execute("UPDATE turns SET state_after=NULL WHERE run_id=?", (old,))
        history = [{"content": [{"toolUse": {"name": "book_hotel", "toolUseId": "abc"}}]},
                   {"content": [{"toolResult": {"toolUseId": "abc", "content": [{"text": json.dumps(booking)}]}}]}]
        self.db.execute("UPDATE runs SET history=?,config='{}' WHERE id=?", (dump(history), old))
        rows = self.rows()
        self.assertTrue(rows[old]["confirmed"] and rows[current]["confirmed"])
        self.assertFalse(rows[old]["pair_eligible"])
        self.assertEqual(rows[old]["system_style"], "")
