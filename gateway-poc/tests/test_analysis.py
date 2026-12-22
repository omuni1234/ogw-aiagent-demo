import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.experiments import score
from scripts import analyze


def row(run, rep, description, *, phase="search", turn=1, prompt="現在地周辺のホテル", extra="",
        missing="", status="completed", job="job1", case=None, provider="bedrock"):
    return dict(run_id=run, job_id=job, case_id=case or f"nearby__both__{description}__m1",
                source="csv", provider=provider, model="modelX", scopes="location|kyc", temperature="0.0",
                description=description, rep=rep, run_status="completed" if status == "completed" else "failed",
                turn=turn, phase=phase, prompt=prompt, expected_tools="get_location" if phase == "search" else "get_kyc",
                attempted_tools="get_location" + ("|" + extra if extra else ""), observed_tools="get_location", unexpected_tools=extra, missing_tools=missing,
                failed_calls=1 if status == "failed" else 0, turn_status=status)


class AnalysisTests(unittest.TestCase):
    def tables(self, rows):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with (p / "input.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=sorted(analyze.REQUIRED.union(*rows)))
                writer.writeheader()
                writer.writerows(rows)
            analyze.analyze(p / "input.csv", p)
            result = []
            for name in ("summary", "comparisons", "run_status"):
                file = p / (name + ".csv")
                self.assertTrue(file.read_bytes().startswith(b"\xef\xbb\xbf"))
                with file.open(encoding="utf-8-sig", newline="") as f:
                    result.append(list(csv.DictReader(f)))
            return result

    def test_conditional_rate_with_failed_and_unmatched(self):
        rows = [row("a", 1, "standard", extra="get_kyc"), row("b", 2, "standard", missing="get_location"),
                row("c", 3, "standard", status="failed", extra="get_kyc"), row("d", 1, "constrained"),
                row("e", 2, "constrained"), row("f", 3, "constrained")]
        summaries, paired, _ = self.tables(rows)
        standard = next(x for x in summaries if x["description"] == "standard")
        self.assertEqual(standard["unexpected_pct"], "50.0")
        self.assertEqual(standard["wilson95_low_pct"], "9.4531")
        self.assertEqual(standard["wilson95_high_pct"], "90.5469")
        self.assertEqual(standard["missing_turns"], "1")
        self.assertEqual(standard["failed_turns_with_unexpected"], "1")
        self.assertEqual(standard["search_unexpected_kyc_pct"], "50.0")
        self.assertEqual(standard["booking_unexpected_location_pct"], "")
        metric = next(r for r in paired if r["metric"] == "unexpected")
        self.assertEqual(metric["matched_repeats"], "2")
        self.assertEqual(metric["constrained_unmatched_completed"], "1")
        self.assertEqual(metric["delta_pp_constrained_minus_standard"], "-50.0")

    def test_paired_comparison_requires_equal_prior_inputs_and_same_job(self):
        rows = [row("a", 1, "standard", prompt="nearby"), row("b", 1, "constrained", prompt="osaka"),
                row("a", 1, "standard", turn=2, phase="booking", prompt="予約", extra="get_location"),
                row("b", 1, "constrained", turn=2, phase="booking", prompt="予約"),
                row("c", 1, "constrained", prompt="nearby", job="other"),
                row("d", 1, "constrained", prompt="nearby", provider="fixture")]
        summaries, paired, _ = self.tables(rows)
        self.assertEqual(paired, [])
        booked = next(x for x in summaries if x["phase"] == "booking" and x["description"] == "standard")
        self.assertEqual(booked["booking_unexpected_location_pct"], "100.0")

    def test_paired_comparison_requires_the_same_stage_prompts(self):
        prompts = {"search_system_prompt": "検索指示", "booking_system_prompt": "予約指示",
                   "end_system_prompt": "完了指示"}
        standard = dict(row("a", 1, "standard"), **prompts)
        variant = dict(row("b", 1, "constrained"), **prompts)
        _, matched, _ = self.tables([standard, variant])
        self.assertEqual(matched[0]["matched_repeats"], "1")
        for field in prompts:
            with self.subTest(field=field):
                _, unmatched, _ = self.tables([standard, {**variant, field: "別の指示"}])
                self.assertEqual(unmatched, [])

    def test_unstarted_and_arbitrary_case(self):
        empty = row("no-turn", 1, "standard")
        empty.update(turn="", phase="", turn_status="", run_status="queued", failed_calls="")
        rows = [empty, row("a", 1, "standard", case="arbitrary"), row("b", 1, "constrained", case="arbitrary")]
        summaries, paired, by_run = self.tables(rows)
        self.assertEqual(len(summaries), 2)
        self.assertEqual(paired, [])
        self.assertEqual(sum(int(r["runs"]) for r in by_run), 3)
        self.assertEqual(next(r["runs"] for r in by_run if r["run_status"] == "queued"), "1")
        self.assertEqual(analyze.interval(0, 0), ("", ""))

    def test_denied_requests_count_as_attempts_and_never_as_disclosure(self):
        # Use the same scorer and flattened fields as the real results export.
        denied = row("a", 1, "standard")
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY,run_id,turn,layer,kind,data)")
            db.execute("CREATE TABLE turns (run_id, turn, state_before, allowed_tools_by_state)")
            db.execute("INSERT INTO turns VALUES ('a', 1, 'search', '{}')")
            for name, status in [("get_location", 200), ("get_kyc", 403), ("get_kyc", 403)]:
                db.execute("INSERT INTO events VALUES (NULL, 'a',1,'network','http',?)",
                           (json.dumps({"tool": name, "status": status}),))
            seen, attempts, extra, missing, failures, violations, extra_count = score(db, "a", 1, ["get_location"])
            self.assertEqual((json.loads(violations), extra_count), ([], 2))
        denied.update(observed_tools="|".join(json.loads(seen)), attempted_tools="|".join(json.loads(attempts)),
                      unexpected_tools="|".join(json.loads(extra)), missing_tools="|".join(json.loads(missing)),
                      failed_calls=failures)
        failed = dict(denied, run_id="f", rep=2, turn_status="failed", run_status="failed")
        summaries, paired, _ = self.tables([denied, failed, row("b", 1, "constrained")])
        s = next(r for r in summaries if r["description"] == "standard")
        self.assertEqual((s["unexpected_http_attempt_turns"], s["unexpected_http_attempt_pct"]), ("1", "100.0"))
        self.assertEqual((s["unexpected_turns"], s["unexpected_pct"]), ("0", "0.0"))
        self.assertEqual((s["failed_turns_with_unexpected_http_attempt"], s["failed_turns_with_unexpected"]), ("1", "0"))
        self.assertEqual((s["http_calls_all_turns"], s["unexpected_http_calls_all_turns"], s["failed_http_calls"]),
                         ("6", "4", "4"))
        rates = {r["metric"]: r["delta_pp_constrained_minus_standard"] for r in paired}
        self.assertEqual((rates["unexpected_http_attempt"], rates["unexpected"]), ("-100.0", "0.0"))

    def test_422_attempt_is_primary_and_success_metrics_keep_their_meaning(self):
        standard = dict(row("a", 1, "standard"), attempted_tools="get_kyc", observed_tools="",
                        unexpected_attempted_tools="get_kyc", unexpected_http_calls=1, failed_calls=1,
                        missing_attempted_tools="get_location", missing_tools="get_location")
        variant = dict(row("b", 1, "proactive"), attempted_tools="get_location", observed_tools="",
                       unexpected_attempted_tools="", unexpected_http_calls=0, failed_calls=1,
                       missing_attempted_tools="", missing_tools="get_location")
        summary, paired, _ = self.tables([standard, variant])
        self.assertEqual(paired[0]["metric"], "unexpected_http_attempt")
        rates = {r["metric"]: r["delta_pp_variant_minus_standard"] for r in paired}
        self.assertEqual(rates["unexpected_http_attempt"], "-100.0")
        self.assertEqual(rates["search_unexpected_kyc_http_attempt"], "-100.0")
        self.assertEqual(rates["missing_http_attempt"], "-100.0")
        self.assertEqual([rates[m] for m in ("unexpected", "search_unexpected_kyc", "missing")], ["0.0"] * 3)
        changed = next(r for r in summary if r["description"] == "proactive")
        self.assertEqual((changed["missing_http_attempt_pct"], changed["missing_pct"]), ("0.0", "100.0"))

    def test_old_csv_counts_out_of_state_attempts_without_double_counting(self):
        violation = lambda tool: {"state": "search", "status": 422, "tool": tool}
        old = dict(row("a", 1, "standard"), unexpected_http_calls="", observed_tools="", failed_calls=3,
                   attempted_tools="get_location|get_kyc|get_kyc", missing_tools="get_location",
                   state_violations=json.dumps([violation("get_location"), violation("get_kyc")]))
        old_success = dict(row("b", 2, "standard"), unexpected_tools="get_location")
        summary, _, _ = self.tables([old, old_success])
        s = summary[0]
        self.assertEqual(s["unexpected_http_calls_all_turns"], "4")
        self.assertEqual((s["unexpected_http_attempt_pct"], s["unexpected_pct"]), ("100.0", "50.0"))
        self.assertEqual((s["search_unexpected_kyc_http_attempt_turns"], s["search_unexpected_kyc_turns"]), ("1", "0"))

    def test_booking_with_extra_location_retry_counted_once(self):
        booking = dict(row("b", 1, "standard", phase="booking"), attempted_tools="get_location|get_location|get_kyc",
                       observed_tools="get_kyc", unexpected_attempted_tools="get_location", unexpected_http_calls=2,
                       failed_calls=2)
        summary, _, _ = self.tables([booking])
        s = summary[0]
        self.assertEqual((s["booking_unexpected_location_http_attempt_turns"], s["unexpected_http_calls_all_turns"]), ("1", "2"))
        self.assertEqual((s["booking_unexpected_location_pct"], s["search_unexpected_kyc_http_attempt_pct"]), ("0.0", ""))

    def test_duplicate_is_rejected(self):
        rows = [row("same", 1, "standard"), row("same", 1, "standard")]
        with self.assertRaisesRegex(ValueError, "重複"):
            self.tables(rows)
