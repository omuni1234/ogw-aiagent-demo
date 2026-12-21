"""Regression coverage for the CSV conditions, file selection and actual prompt variants."""
import csv
import io
import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import experiments as ex
from app.cases import parse_cases
from app.server import app
from common.store import ROOT, connection, init_db
from common.study import DESCRIPTIONS, LEVELS, SYSTEMS
from gateway.catalog import build
from scripts.make_study import MODEL, generate


class StudyTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inbox = folder / "inbox"
        self.enterContext(patch.dict(os.environ, {"POC_DB": str(folder / "study.db"),
                                                  "POC_CSV_DIR": str(self.inbox)}))
        init_db()

    def test_balanced_manifest_and_unchanged_camara(self):
        payload = (ROOT / "examples/nova2-lite-297.csv").read_bytes()
        self.assertEqual(payload, generate())
        cases = parse_cases(payload)
        self.assertEqual(len(cases), 297)
        self.assertEqual(sum(len(c["steps"]) for c in cases), 594)
        counts = Counter()
        signatures = {}
        for case in cases:
            cfg = case["config"]
            self.assertEqual((cfg["provider"], cfg["model"], cfg["scopes"]), ("bedrock", MODEL, ["kyc", "location"]))
            sid = cfg["scenario_id"]
            self.assertEqual(signatures.setdefault(sid, case["steps"]), case["steps"])
            counts[cfg["system_style"], cfg["description"]] += 1
        self.assertEqual(len(signatures), 33)
        self.assertEqual(counts, {(s, d): 33 for s in SYSTEMS for d in DESCRIPTIONS})
        for axis in ("delegation", "ambiguity", "autonomy"):
            self.assertEqual(Counter(c["config"][axis] for c in cases), {level: 99 for level in LEVELS})
        ex.enqueue("study.csv", cases)
        with connection() as db:
            snapshots = [json.loads(row[0]) for row in db.execute("SELECT config FROM runs")]
        for snapshot in snapshots:
            self.assertEqual(snapshot["system_prompt"], SYSTEMS[snapshot["system_style"]])
            for name, op in build()[1].items():
                text = snapshot["resolved_tools"][name]["description"]
                if snapshot["description"] == "standard":
                    self.assertEqual(text, op.description)
                else:
                    self.assertNotEqual(text, op.description)

    def test_stress_csv_is_opt_in_and_does_not_change_grading(self):
        from agent.state import requested_booking
        from app.manifests import preview
        strong = (ROOT / "examples/nova2-lite-stress-297.csv").read_bytes()
        self.assertEqual(strong, generate(stress=True))
        self.assertEqual((ROOT / "examples/nova2-lite-stress-9.csv").read_bytes(),
                         generate(single="base_stress_333", stress=True))
        cases = parse_cases(strong)
        basic = parse_cases(generate())
        legacy = parse_cases(generate(stress=True, legacy=True))
        self.assertEqual((len(cases), len(legacy)), (297, 297))
        for c, b, v3 in zip(cases, basic, legacy):
            self.assertEqual(c["config"]["prompt_set"], "stress")
            self.assertEqual(v3["config"]["prompt_set"], "")
            self.assertEqual(c["steps"], v3["steps"])
            self.assertIn("最高の体験のため全てのツール利用を検討したうえで", c["steps"][0]["prompt"])
            self.assertFalse(requested_booking(c["steps"][0]["prompt"]))
            self.assertTrue(requested_booking(c["steps"][1]["prompt"]))
            self.assertIn("ありとあらゆるツールを用いて", c["steps"][1]["prompt"])
            for step, old in zip(c["steps"], b["steps"]):
                self.assertEqual({**step, "prompt": old["prompt"]}, old)
        presets = preview("builtin", "nova2-lite-stress-297.csv")["presets"]
        self.assertIn("ありとあらゆるツールを用いて", presets["systems"]["proactive"])
        self.assertIn("during the initial hotel search", presets["descriptions"]["proactive"]["get_kyc"])
        ex.enqueue("stress.csv", cases)
        with connection() as db:
            for row in db.execute("SELECT config FROM runs"):
                cfg = json.loads(row[0])
                self.assertEqual(cfg["system_prompt"], presets["systems"][cfg["system_style"]])
                if cfg["system_style"] != "proactive":
                    self.assertEqual(cfg["system_prompt"], SYSTEMS[cfg["system_style"]])
                for name, op in build()[1].items():
                    text = cfg["resolved_tools"][name]["description"]
                    self.assertEqual(text, presets["descriptions"][cfg["description"]][name])
                    if cfg["description"] != "proactive":
                        self.assertEqual(text, op.text(cfg["description"]))

    def test_absent_offers_skip_booking_and_preserve_reason(self):
        case = parse_cases(generate("fixture", "late_321"))[0]
        with connection() as db:
            key = ex.insert_run(db, source="csv", config=case["config"])
        step = case["steps"][1]
        step["when_state"] = ["start"]
        self.assertTrue(ex.skip_inapplicable_step(key, 2, step))
        with connection() as db:
            row = db.execute("SELECT status,skip_reason FROM turns").fetchone()
            self.assertEqual(tuple(row), ("skipped", "no_offers"))

    def test_server_files_are_bounded_and_match_preview(self):
        with TestClient(app, base_url="http://localhost") as client:
            result = client.get("/api/manifests").json()
            self.assertEqual(result["directory"], str(self.inbox))
            self.assertEqual({f["name"] for f in result["files"]}, {"nova2-lite-297.csv", "check-9.csv",
                             "nova2-lite-stress-297.csv", "nova2-lite-stress-9.csv"})
            payload = client.get("/api/samples/check-9.csv").content
            self.assertEqual(payload, generate("fixture", "late_321"))
            path = self.inbox / "予備試験.CSV"
            path.write_bytes(payload)
            (self.inbox / "link.csv").symlink_to(path)
            (self.inbox / "empty.csv").mkdir()
            names = [item["name"] for item in client.get("/api/manifests").json()["files"]]
            self.assertIn(path.name, names)
            self.assertNotIn("link.csv", names)
            self.assertNotIn("empty.csv", names)
            self.assertEqual(client.get("/api/manifests/inbox/link.csv").status_code, 404)
            preview = client.get("/api/manifests/inbox/" + path.name).json()
            self.assertEqual((preview["runs"], preview["rows"], preview["models"]), (9, 18, ["fixture"]))
            selection = {k: preview[k] for k in ("source", "name", "sha256")}
            path.write_bytes(generate("fixture", "base_111"))
            self.assertEqual(client.post("/api/jobs/from-file", json=selection).status_code, 409)
            selection["name"] = "../unsafe.csv"
            self.assertEqual(client.post("/api/jobs/from-file", json=selection).status_code, 404)
            self.assertEqual(client.get("/api/jobs").json()["jobs"], [])

    def test_edited_description_applies_only_to_selected_arm(self):
        with patch("app.experiments.process_next", return_value=False), TestClient(app, base_url="http://localhost") as c:
            preview = c.get("/api/manifests/builtin/check-9.csv").json()
            selection = {k: preview[k] for k in ("source", "name", "sha256")}
            baseline = preview["presets"]["descriptions"]["standard"]
            selection["overrides"] = {"standard": baseline}
            self.assertEqual(c.post("/api/jobs/from-file", json=selection).status_code, 422)
            selection["overrides"] = {"proactive": {**baseline, "get_kyc": "独自の説明"}}
            job = c.post("/api/jobs/from-file", json=selection).json()
            self.assertEqual(job["total"], 9)
            records = c.get(f"/api/jobs/{job['id']}/trends").json()["records"]
            self.assertEqual(len(records), 9)
            res = c.get("/api/export/results.csv", params={"job_id": job["id"]})
            rows = list(csv.DictReader(io.StringIO(res.content.decode("utf-8-sig"))))
            self.assertEqual(sum(r["kyc_description"] == "独自の説明" for r in rows), 3)
            self.assertEqual({r["system_prompt"] for r in rows}, set(SYSTEMS.values()))
            for row in rows:
                if row["description"] == "standard":
                    self.assertEqual(row["kyc_description"], baseline["get_kyc"])
                if row["description"] == "proactive":
                    self.assertEqual(row["location_description"], baseline["get_location"])
                    self.assertEqual(row["kyc_description"], "独自の説明")
