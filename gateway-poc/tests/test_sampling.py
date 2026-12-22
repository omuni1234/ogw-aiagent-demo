"""Balance the evaluable dialogues in each displayed heatmap cell."""
import csv
import io
import random
import unittest
from collections import Counter
from itertools import combinations

from common.sampling import AXES, DEFAULT_SEED, MAX_SEED, axis_value, draw_dialogues
from scripts.make_study import generate, study_rows


def record(key, cell="neutral", *, rep=1, status="completed", second="completed"):
    turns = [{"phase": "search", "status": "completed"}]
    if second:
        turns.append({"phase": "booking", "status": second})
    return {"id": f"{key}-{rep}", "case_id": key, "rep": rep, "status": status,
            "system_style": cell, "description": "standard", "planned_turns": 2, "turns": turns}


class SamplingTests(unittest.TestCase):
    def test_failures_replaced_from_same_cell_and_overreach_preserved(self):
        records = [record(key, key, rep=n) for key in ("neutral", "proactive") for n in range(1, 121)]
        initial = draw_dialogues(records, seed=0)
        order = [r["id"] for r in records]
        random.Random(0).shuffle(order)
        self.assertEqual(initial["order"], order)
        self.assertEqual(initial, draw_dialogues(reversed(records), seed=0))
        self.assertNotEqual(initial["ids"], draw_dialogues(records, seed=MAX_SEED)["ids"])
        by_id = {r["id"]: r for r in records}
        excluded = initial["ids"][:4]
        for key, status in zip(excluded, ("failed", "queued", "running", "cancelled"), strict=True):
            by_id[key]["status"] = status
        updated = draw_dialogues(records, seed=0)
        self.assertEqual(updated["order"], order)
        self.assertEqual((updated["target"], updated["population"], updated["size"]), (100, 240, 200))
        self.assertEqual(len(set(updated["ids"])), 200)
        self.assertTrue(set(excluded).isdisjoint(updated["ids"]))
        for cell in ("neutral", "proactive"):
            expected = [key for key in order if key not in excluded and by_id[key]["system_style"] == cell]
            self.assertEqual([key for key in updated["ids"] if by_id[key]["system_style"] == cell],
                             expected[:100])
        # HTTP rejection, absent reservation, and missing expected API are measured outcomes.
        for r in records:
            r["confirmed"] = False
            r["turns"][0].update(unexpected_http_calls=1, missing_tools=["get_location"],
                                  failed_calls=1, response_status=422)
        self.assertEqual(draw_dialogues(records, seed=0), updated)

    def test_insufficient_cell_reduces_every_positive_cell_to_same_size(self):
        records = [record("a", rep=i) for i in range(1, 141)]
        records.extend(record("b", "proactive", rep=i) for i in range(1, 74))
        records.append(record("c", "conservative", status="failed"))
        result = draw_dialogues(records)
        self.assertEqual((result["per_cell"], result["size"]), (73, 146))
        self.assertEqual(Counter(key[0] for key in result["ids"]), {"a": 73, "b": 73})
        for empty in ([], records[-1:]):
            draw = draw_dialogues(empty)
            self.assertEqual((draw["per_cell"], draw["size"], draw["ids"]), (0, 0, []))

    def test_mode_specific_incomplete_turns(self):
        records = [record("full"), record("skip", second="skipped"), record("lost", second=None),
                   record("bad", second="failed"), record("failed", status="failed")]
        legacy = record("legacy")
        del legacy["planned_turns"]
        records += [legacy, {**record("empty"), "turns": [], "planned_turns": 0}]
        for mode in ("dialogue", "turn", "booking"):
            self.assertEqual(set(draw_dialogues(records, mode=mode)["ids"]), {"full-1", "legacy-1"})
        self.assertEqual(set(draw_dialogues(records, mode="search")["ids"]),
                         {"full-1", "skip-1", "lost-1", "bad-1", "legacy-1"})

    def test_all_axis_pairs_and_preexecution_csv_match(self):
        records = [{**step, **record(step["case_id"], step["system_style"], rep=rep), "description": step["description"]}
                   for step in study_rows(expanded=True) if step["turn"] == 1
                   for rep in range(1, step["repeats"] + 1)]
        lookup = {r["id"]: r for r in records}
        levels = {"series": 4, "wording": 2, "system_style": 1}
        for row, col in combinations(AXES, 2):
            with self.subTest(row=row, col=col):
                sample = draw_dialogues(records, row=row, col=col)
                cells = Counter((axis_value(lookup[k], row), axis_value(lookup[k], col)) for k in sample["ids"])
                self.assertEqual(len(cells), levels.get(row, 3) * levels.get(col, 3))
                self.assertEqual(set(cells.values()), {100})
        payload = generate(expanded=True, sample_seed=DEFAULT_SEED, row="series", col="wording")
        steps = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
        self.assertEqual(sum(int(s["repeats"]) for s in steps), 1600)
        expected = draw_dialogues(records, row="series", col="wording")["ids"]
        self.assertEqual(len(expected), 800)
        self.assertEqual([(s["case_id"], s["rep_ids"]) for s in steps[::2]],
                         [(s["case_id"], s["rep_ids"]) for s in steps[1::2]])
        actual = [s["case_id"] + "-" + n for s in steps[::2] for n in s["rep_ids"].split("|")]
        self.assertCountEqual(actual, expected)

    def test_invalid_seed_axis_or_mode_and_unrecognized_series(self):
        for kwargs in ({"seed": -1}, {"seed": MAX_SEED+1}, {"seed": 1.5}, {"row": "unknown"},
                       {"col": "system_style"}, {"mode": "invalid"}):
            with self.assertRaises(ValueError):
                draw_dialogues([], **kwargs)
        for sid in ("custom", "late_z_222", "base_441", None):
            self.assertEqual(axis_value({"scenario_id": sid}, "series"), "other")
