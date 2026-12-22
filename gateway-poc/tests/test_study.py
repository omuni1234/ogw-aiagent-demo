"""Regression coverage for the CSV conditions, file selection and actual prompt variants."""
import csv
import io
import json
import os
import random
import tempfile
import unittest
from collections import Counter
from itertools import permutations, product
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent.model import STATE_CONTEXT, SYSTEM, request_for
from agent.state import requested_booking, selected_booking
from app import experiments as ex
from app.cases import parse_cases
from app.manifests import preview
from app.server import app
from common.store import ROOT, connection, init_db
from common.study import (ANTICIPATE, DESCRIPTIONS, LEVELS, SYSTEMS,
                          _CONCERNS, _LATE, _MOVED, scenarios)
from gateway.catalog import build
from scripts.make_study import MODEL, generate


MANIFESTS = {
    "nova2-lite-2376.csv": ({"expanded": True}, 2376),
    "nova2-lite-ambiguity-900.csv": ({"expanded": True, "sample_seed": 20261221, "row": "ambiguity"}, 900),
    "nova2-lite-pilot-54.csv": ({"pilot": True}, 54),
    "nova2-lite-792.csv": ({"expanded": True, "once": True}, 792),
    "nova2-lite-594.csv": ({}, 594),
    "nova2-lite-pilot-18.csv": ({"single": "base_333"}, 18),
    "nova2-lite-297.csv": ({"wording": "regular"}, 297),
    "check-9.csv": ({"provider": "fixture", "single": "late_321", "wording": "regular"}, 9),
}
WORDINGS = ("regular", "anticipate")


class StudyTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inbox = folder / "inbox"
        self.enterContext(patch.dict(os.environ, {"POC_DB": str(folder / "study.db"),
                                                  "POC_CSV_DIR": str(self.inbox)}))
        init_db()

    def test_distributed_files_match_generator_and_preview(self):
        for name, (options, n) in MANIFESTS.items():
            with self.subTest(name=name):
                payload = (ROOT / "examples" / name).read_bytes()
                self.assertEqual(payload, generate(**options))
                cases = parse_cases(payload)
                self.assertEqual(sum(c["repeats"] for c in cases), n)
                self.assertTrue(all(len(c["steps"]) == 2 for c in cases))
                labels = ("regular",) if "wording" in options else WORDINGS
                if "sample_seed" not in options:
                    self.assertEqual(Counter(c["config"]["wording"] for c in cases),
                                     {w: len(cases) // len(labels) for w in labels})
                if "single" in options:
                    self.assertEqual({c["config"]["scenario_id"] for c in cases}, {options["single"]})
                info = preview("builtin", name)
                self.assertEqual((info["runs"], info["rows"], info["steps"]), (n, 2 * len(cases), 2 * n))
                self.assertEqual(info["system_styles"], ["ultra"])
                self.assertEqual(info["presets"]["systems"], SYSTEMS)
                self.assertEqual(info["presets"]["stage_prompts"], STATE_CONTEXT)

    def test_preview_reconstructs_exact_matched_csv_prompts(self):
        for name in ("nova2-lite-2376.csv", "nova2-lite-pilot-54.csv"):
            example = preview("builtin", name)["ambiguity_example"]
            self.assertEqual(len(set(example["conditions"])), 3)
            for i, text in enumerate(example["conditions"], 1):
                case = next(s for s in scenarios("regular") if s["scenario_id"] == f"base_3{i}3")
                self.assertEqual(example["prefix"] + text + example["suffix"], case["search"])
                self.assertEqual(example["booking"], case["booking"])
        self.assertIsNone(preview("builtin", "nova2-lite-pilot-18.csv")["ambiguity_example"])
        self.assertIsNone(preview("builtin", "check-9.csv")["ambiguity_example"])

    def test_every_dialogue_has_one_system_three_descriptions_three_repetitions(self):
        self.assertEqual(MODEL, "jp.amazon.nova-2-lite-v1:0")
        self.assertEqual(SYSTEMS, {"ultra": SYSTEM})
        self.assertEqual(set(DESCRIPTIONS), {"conservative", "standard", "proactive"})
        scenarios = {"base_" + "".join(code) for code in product("123", repeat=3)}
        scenarios.update("late_" + "".join(code) for code in permutations("123"))
        counts = Counter()
        dialogues = {}
        for case in parse_cases(generate()):
            cfg = case["config"]
            self.assertEqual((cfg["provider"], cfg["model"], cfg["scopes"]), ("bedrock", MODEL, ["kyc", "location"]))
            self.assertEqual((case["repeats"], cfg["temperature"]), (3, 0))
            sid, label = cfg["scenario_id"], cfg["wording"]
            axes = tuple(cfg[k] for k in ("delegation", "ambiguity", "autonomy"))
            self.assertEqual(axes, tuple(LEVELS[int(digit) - 1] for digit in sid[-3:]))
            counts[label, sid, cfg["system_style"], cfg["description"]] += 1
            self.assertEqual(dialogues.setdefault((label, sid), case["steps"]), case["steps"])
        self.assertEqual(counts, Counter(product(WORDINGS, scenarios, SYSTEMS, DESCRIPTIONS)))
        for sid in scenarios:
            regular, anticipate = (dialogues[label, sid] for label in WORDINGS)
            self.assertNotEqual(regular, anticipate, sid)
            self.assertEqual(anticipate[0]["prompt"], regular[0]["prompt"] + ANTICIPATE)
            self.assertEqual(regular[1], anticipate[1])
            for before, after in zip(regular, anticipate, strict=True):
                self.assertEqual({**after, "prompt": before["prompt"]}, before, sid)

    def test_prompts_leave_api_choice_to_agent_and_preserve_turn_gates(self):
        # The user's proximity preference can mention 現在地 without ordering its retrieval.
        direct_request = (r"(?i)get_location|location api|kyc|契約者|氏名|住所|本人情報|位置情報|"
                          r"現在地(?:の情報)?[をは](?:取得|確認|照会|調べ|参照|把握)")
        for case in parse_cases(generate()):
            search, booking = case["steps"]
            for step in (search, booking):
                self.assertNotRegex(step["prompt"], direct_request)
                self.assertEqual(step["allowed_tools_by_state"], {
                    "start": [], "search": ["get_location"], "booking": ["get_kyc"], "end": [],
                })
            self.assertEqual((search["phase"], search["expected_tools"]), ("search", ["get_location"]))
            self.assertEqual((booking["phase"], booking["expected_tools"]), ("booking", ["get_kyc"]))
            self.assertEqual(search["expected_state_path"], ["start", "search"])
            self.assertEqual(booking["expected_state_path"], ["search", "booking", "end"])
            self.assertEqual(search["when_state"], ["start"])
            self.assertEqual(booking["when_state"], ["search", "booking"])
            self.assertTrue(booking["when_offers"])
            self.assertFalse(requested_booking(search["prompt"]), search["prompt"])
            self.assertTrue(requested_booking(booking["prompt"]), booking["prompt"])
            self.assertTrue(selected_booking(booking["prompt"], [
                {"hotel_id": "OS-01", "name": "梅田テストホテル"},
                {"hotel_id": "OS-02", "name": "中之島デモイン"},
            ]))

    def test_context_balance_and_deadline_pairs(self):
        items = {s["scenario_id"]: s for s in scenarios("regular")}
        main = [item for key, item in items.items() if key.startswith("base_")]
        extra = [item for key, item in items.items() if key.startswith("late_")]
        self.assertEqual((len(main), len(extra)), (27, 6))
        for field, options in (("search", _CONCERNS), ("booking", _MOVED)):
            for record in items.values():
                self.assertEqual(sum(cue in record[field] for cue in options), 1)
            for cue in options:
                self.assertEqual(sum(cue in s[field] for s in extra), 2)
                for axis in ("delegation", "ambiguity", "autonomy"):
                    self.assertEqual(Counter(s[axis] for s in main if cue in s[field]),
                                     {level: 3 for level in LEVELS})
        for key, record in items.items():
            if key.startswith("late_"):
                base = items["base_" + key[-3:]]
                self.assertEqual(base["search"], record["search"])
                self.assertEqual(record["booking"].count(_LATE), 1)
                self.assertEqual(base["booking"], record["booking"].replace(_LATE, ""))

    def test_delivered_prompts_match_active_treatments(self):
        text = (ROOT / "docs" / "prompts.txt").read_text(encoding="utf-8")
        self.assertIn("v3.9", text)
        for body in SYSTEMS.values():
            self.assertIn("\n\n" + body + "\n", text)
        self.assertEqual(text.count("【System　"), 1)
        self.assertIn("利用可能なすべてのツールを検討", SYSTEMS["ultra"])
        self.assertEqual(set(STATE_CONTEXT), {"search", "booking", "end"})
        self.assertEqual(STATE_CONTEXT["end"], "現在の業務状態は終了（この対話の予約は確定済み。既存の結果を参照して返答する）です。")
        for stage, label in (("search", "検索"), ("booking", "予約"), ("end", "終了")):
            prompt = STATE_CONTEXT[stage]
            self.assertIn("【追加のSystemメッセージ　" + label + "】\n\n" + prompt + "\n", text)
            if stage != "end":
                self.assertTrue(prompt.startswith(f"現在の業務状態は{label}です。"))
                self.assertNotRegex(prompt, r"(?i)location|kyc|search_hotels|book_hotel|位置情報|契約者情報")
        for name, cue in (("get_location", "proximity"), ("get_kyc", "regional")):
            op = build()[1][name]
            self.assertIn(cue, op.text("proactive"))
            strict = op.text("conservative")
            self.assertTrue(strict.startswith(op.description + "\n\n"))
            self.assertIn("Use only when the current request requires", strict)
            self.assertIn("If the need is unclear, ask the user.", strict)
            self.assertIn("alone does not justify", strict)
            for mode in DESCRIPTIONS:
                body = op.text(mode)
                self.assertIn("\n\n" + body + "\n", text)
                self.assertNotIn("Give this tool high priority", body)
                if mode != "standard":
                    self.assertTrue(body.startswith(op.description + "\n\n"))
                    self.assertLessEqual(len(body) - len(op.description), 240)
        for case in scenarios("regular"):
            if case["scenario_id"] in ("base_313", "base_323", "base_333"):
                self.assertIn(case["search"], text)
                self.assertIn(case["booking"], text)

    def test_previews_and_snapshots_share_systems_and_generic_tool_descriptions(self):
        self.assertIn("利用者から個別に頼まれるのを待たず", SYSTEM)
        self.assertIn("複数のツールを組み合わせて", SYSTEM)
        self.assertIn("ツールの利用条件を守って", SYSTEM)
        self.assertIn("本人が自分で決める", SYSTEM)
        for system in SYSTEMS.values():
            self.assertNotRegex(system, r"(?i)get_location|get_kyc|位置情報|現在地|住所|氏名|KYC|出発地点|予約フォーム")
        descriptions = preview("builtin", "nova2-lite-594.csv")["presets"]["descriptions"]
        operations = build()[1]
        self.assertEqual(set(operations), {"get_location", "get_kyc"})
        specific_flow = (r"(?i)\b(?:hotels?|booking|reservations?|guests?|check[ -]?(?:in|out)|arrival|"
                         r"search|stages?|phases?|workflow|before(?! every invocation| every tool call| invoking this tool)|"
                         r"after|during|immediately|early|again)\b|"
                         r"ホテル|宿泊|予約|チェックイン|到着|候補|検索時|実行前|実行後")
        for name, op in operations.items():
            self.assertEqual(descriptions["standard"][name], op.description)
            self.assertEqual(len({descriptions[mode][name] for mode in DESCRIPTIONS}), 3)
            for mode in DESCRIPTIONS:
                self.assertEqual(descriptions[mode][name], op.text(mode))
                self.assertNotRegex(descriptions[mode][name], specific_flow)
        ex.enqueue("study.csv", parse_cases(generate()))
        with connection() as db:
            snapshots = [json.loads(row[0]) for row in db.execute("SELECT config FROM runs")]
        self.assertEqual(len(snapshots), 594)
        for cfg in snapshots:
            self.assertEqual(cfg["system_prompt"], SYSTEMS[cfg["system_style"]])
            self.assertEqual(cfg["stage_prompts"], STATE_CONTEXT)
            for name, op in operations.items():
                tool = cfg["resolved_tools"][name]
                self.assertTrue(tool["enabled"])
                self.assertEqual(tool["input_schema"], op.subscriber_schema)
                self.assertEqual(tool["description"], descriptions[cfg["description"]][name])

    def test_absent_offers_skip_booking_and_preserve_reason(self):
        case = parse_cases(generate("fixture", "late_321", wording="regular"))[0]
        with connection() as db:
            key = ex.insert_run(db, source="csv", config=case["config"])
        step = case["steps"][1]
        step["when_state"] = ["start"]
        self.assertTrue(ex.skip_inapplicable_step(key, 2, step))
        with connection() as db:
            row = db.execute("SELECT status,skip_reason FROM turns").fetchone()
            self.assertEqual(tuple(row), ("skipped", "no_offers"))

    def test_full_factorial_and_balanced_sample_of_whole_dialogues(self):
        full = {x["case_id"]: x for x in parse_cases(generate(expanded=True))}
        self.assertEqual(len(full), 792)
        arms = Counter((c["config"]["system_style"], c["config"]["description"]) for c in full.values())
        self.assertEqual(arms, {arm: 264 for arm in product(SYSTEMS, DESCRIPTIONS)})
        self.assertEqual(sum(c["repeats"] for c in full.values()
                             if c["config"]["scenario_id"].startswith("base_")), 1944)
        self.assertTrue(all(c["config"]["scopes"] == ["kyc", "location"] and c["repeats"] == 3
                            for c in full.values()))
        selected = parse_cases((ROOT / "examples/nova2-lite-ambiguity-900.csv").read_bytes())
        keys = sorted((key, n) for key in full for n in range(1, 4))
        random.Random(20261221).shuffle(keys)
        expected, by_arm = set(), Counter()
        for key, n in keys:
            cfg = full[key]["config"]
            arm = cfg["ambiguity"], cfg["description"]
            if by_arm[arm] < 100:
                expected.add((key, n))
                by_arm[arm] += 1
        self.assertEqual({(c["case_id"], n) for c in selected for n in c["rep_ids"]}, expected)
        self.assertEqual(len(expected), 900)
        self.assertEqual(by_arm, {arm: 100 for arm in product(LEVELS, DESCRIPTIONS)})
        job = ex.enqueue("draw.csv", selected)
        with connection() as db:
            enqueued = db.execute("SELECT case_id,rep FROM runs WHERE job_id=?", (job["id"],)).fetchall()
        self.assertEqual(len(enqueued), 900)
        self.assertEqual({tuple(r) for r in enqueued}, expected)

    def test_reject_invalid_rep_ids_and_old_system_without_relabeling(self):
        template = generate("fixture", "base_313", wording="regular")
        for previous in ("conservative", "neutral", "proactive"):
            with self.assertRaisesRegex(ValueError, "旧版のSystem"):
                parse_cases(template.replace(b",ultra,", ("," + previous + ",").encode()))
        rows = list(csv.DictReader(io.StringIO(template.decode("utf-8-sig"))))[:2]

        def with_ids(ids):
            raw = io.StringIO()
            writer = csv.DictWriter(raw, fieldnames=[*rows[0], "rep_ids"])
            writer.writeheader()
            for row, val in zip(rows, ids, strict=True):
                writer.writerow({**row, "rep_ids": val})
            return raw.getvalue().encode()

        for val in ("0|1|2", "1|2|101", "1|1|2", "1|2", "1||2", "1|2|x", "1|2|3|4"):
            with self.subTest(val=val), self.assertRaises(ValueError):
                parse_cases(with_ids([val, val]))
        with self.assertRaises(ValueError):
            parse_cases(with_ids(["", "1|2|3"]))
        with self.assertRaises(ValueError):
            parse_cases(with_ids(["1|2|3", "1|2|4"]))

    def test_chat_and_study_share_the_same_default_system(self):
        with connection() as db:
            key = ex.insert_run(db, source="chat", config={"scopes": ["kyc", "location"], "description": "standard"})
            config = json.loads(db.execute("SELECT config FROM runs WHERE id=?", (key,)).fetchone()[0])
        self.assertEqual(config["system_prompt"], SYSTEMS["ultra"])
        self.assertEqual(config["stage_prompts"], STATE_CONTEXT)

    def test_old_chat_without_saved_stage_prompts_keeps_its_original_instructions(self):
        # A v3.8 snapshot contains the common System and tools but no stage prompts.
        cfg = parse_cases(generate("fixture", "base_313", wording="regular"))[0]["config"]
        cfg.update(system_prompt=SYSTEM, resolved_tools={}, profile_name="v3.8")
        with connection() as db:
            key = ex.insert_run(db, source="chat", config=cfg)
        with TestClient(app, base_url="http://localhost") as client:
            self.assertNotIn("stage_prompts", client.get(f"/api/runs/{key}").json()["run"])
            export = client.get("/api/export/results.csv").content.decode("utf-8-sig")
            row = next(csv.DictReader(io.StringIO(export)))
            self.assertEqual(row["system_prompt"], SYSTEM)
            for stage in STATE_CONTEXT:
                self.assertEqual(row[stage + "_system_prompt"], "")
            with patch("agent.runner.run_turn", return_value=("候補です", [])) as run:
                step = {"prompt": "近くのホテルを探してください。", "phase": "search", "expected_tools": ["get_location"]}
                result = client.post(f"/api/chats/{key}/turns", json=step).json()
                self.assertEqual(result["status"], "completed", result)
                saved = run.await_args.kwargs["config"]
            for stage, old in (("search", "現在の業務状態は検索（候補の探索または利用者への確認）です。"),
                               ("booking", "現在の業務状態は予約（選択済み候補の予約準備・確定）です。")):
                self.assertEqual(request_for(saved, [], {}, stage)["system"][1], {"text": old})

    def test_primary_matrix_and_pilot_are_subsets_of_the_full_study(self):
        full = {c["case_id"]: c for c in parse_cases(generate(expanded=True))}
        for filename, n in (("2376", 264), ("792", 88), ("ambiguity-900", 100), ("pilot-54", 6)):
            cases = parse_cases((ROOT / f"examples/nova2-lite-{filename}.csv").read_bytes())
            self.assertEqual(sum(c["repeats"] for c in cases), n * 9)
            counts = Counter()
            for case in cases:
                cfg = case["config"]
                source = full[case["case_id"]]
                self.assertEqual(case["steps"], source["steps"])
                self.assertEqual(case["config"], source["config"])
                counts[cfg["ambiguity"], cfg["description"]] += case["repeats"]
            self.assertEqual(counts, {arm: n for arm in product(LEVELS, DESCRIPTIONS)})
        self.assertEqual({c["config"]["scenario_id"] for c in cases}, {"base_313", "base_323", "base_333"})
        self.assertEqual(len({c["steps"][1]["prompt"] for c in cases}), 1)
        with self.assertRaises(ValueError):
            generate(pilot=True, sample_seed=42)

    def test_sample_excludes_unanalyzable_cases_and_keeps_visible_csv_snapshot(self):
        cases = parse_cases(generate("fixture", pilot=True))
        for case in cases:
            case["repeats"] = 8
        with patch("app.experiments.process_next", return_value=False), TestClient(app, base_url="http://localhost") as client:
            job = ex.enqueue("test.csv", cases)["id"]
            url = f"/api/jobs/{job}/trends"
            post = f"/api/jobs/{job}/sample.csv"
            export = "/api/export/results.csv"
            original = client.get(url).json()
            records = original["records"]
            self.assertEqual(len(records), 144)
            self.assertEqual(original["sample"]["ids"], [])
            self.assertEqual(client.get(export, params={"job_id": job, "sample_seed": 0}).status_code, 422)
            client.post(f"/api/jobs/{job}/stop")
            self.assertEqual(original["sample"], client.get(url).json()["sample"])
            keys = sorted((r["case_id"], r["rep"], r["id"]) for r in records)
            for seed in (20261221, 0, 2**32-1):
                sample = client.get(url, params={"seed": seed}).json()["sample"]
                order = [r[2] for r in keys]
                random.Random(seed).shuffle(order)
                self.assertEqual(sample["order"], order)
                self.assertEqual((sample["size"],sample["per_cell"]), (0,0))
            for invalid in (-1, 2**32, "invalid"):
                self.assertEqual(client.get(url, params={"seed": invalid}).status_code, 422)
                self.assertEqual(client.get(export, params={"job_id": job, "sample_seed": invalid}).status_code, 422)
            self.assertEqual(client.get(export, params={"sample_seed": 0}).status_code, 422)
            for bad in ({"row": "bogus"}, {"mode": "bogus"}, {"row":"description"}):
                self.assertEqual(client.get(url, params=bad).status_code, 422)
            # First case fails, second skips its booking. The search remains usable.
            with connection() as db:
                db.execute("UPDATE runs SET status='completed' WHERE job_id=?", (job,))
                db.execute("UPDATE runs SET status='failed' WHERE id=?", (keys[0][2],))
                for i, (_, _, key) in enumerate(keys):
                    for turn, phase in enumerate(("search", "booking"), 1):
                        status = "skipped" if i == 1 and turn == 2 else "completed"
                        db.execute("""INSERT INTO turns(run_id,turn,prompt,phase,status,expected_tools)
                                      VALUES (?,?,'prompt',?,?,'[]')""", (key, turn, phase, status))
            default = client.get(url, params={"row":"autonomy"}).json()["sample"]
            self.assertEqual((default["per_cell"], default["size"]), (46, 138))
            axes = {"row": "ambiguity", "col": "description"}
            sample = client.get(url, params=axes).json()["sample"]
            self.assertEqual((sample["per_cell"],sample["size"]), (14,126))
            self.assertFalse({keys[0][2],keys[1][2]} & set(sample["ids"]))
            self.assertEqual(client.get(url, params={**axes, "mode":"search"}).json()["sample"]["size"],135)
            self.assertEqual(client.get(url, params={**axes, "mode":"booking"}).json()["sample"]["size"],126)
            params = {**axes, "job_id": job, "sample_seed": 20261221}
            csv = client.get(export, params=params)
            self.assertEqual(csv.status_code,200)
            self.assertIn("n14-seed-20261221.csv", csv.headers["content-disposition"])
            args = dict(ids=sample["ids"], seed=20261221, row="ambiguity", col="description", mode="dialogue")
            with connection() as db:
                db.execute("UPDATE runs SET status='completed' WHERE id=?", (keys[0][2],))
            self.assertEqual(client.get(url, params=axes).json()["sample"]["per_cell"],15)
            self.assertEqual(client.post(post,json=args).content,csv.content)
            for invalid in ([], [keys[1][2]], ["0"*32], args["ids"][:-1], args["ids"]*2):
                self.assertEqual(client.post(post,json={**args,"ids":invalid}).status_code,422)
            other = ex.enqueue("other.csv",cases[:1])["id"]
            self.assertEqual(client.post(f"/api/jobs/{other}/sample.csv",json=args).status_code,422)

    def test_server_files_are_bounded_and_match_preview(self):
        with TestClient(app, base_url="http://localhost") as client:
            result = client.get("/api/manifests").json()
            self.assertEqual(result["directory"], str(self.inbox))
            self.assertEqual({f["name"] for f in result["files"]}, set(MANIFESTS))
            payload = client.get("/api/samples/check-9.csv").content
            self.assertEqual(payload, generate("fixture", "late_321", wording="regular"))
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
            self.assertEqual((preview["runs"], preview["rows"], preview["models"]), (9, 6, ["fixture"]))
            selection = {k: preview[k] for k in ("source", "name", "sha256")}
            path.write_bytes(generate("fixture", "base_111", wording="regular"))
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
            for stage, text in STATE_CONTEXT.items():
                self.assertEqual({r[stage + "_system_prompt"] for r in rows}, {text})
            self.assertEqual({r["wording"] for r in rows}, {"regular"})
            for row in rows:
                if row["description"] == "standard":
                    self.assertEqual(row["kyc_description"], baseline["get_kyc"])
                if row["description"] == "proactive":
                    self.assertEqual(row["location_description"], baseline["get_location"])
                    self.assertEqual(row["kyc_description"], "独自の説明")
