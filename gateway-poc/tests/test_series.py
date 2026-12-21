"""Check that the four language series preserve the same experimental design."""
import json
import unittest

from agent.fixture import respond
from agent.hotels import search_hotels
from agent.state import requested_booking, selected_booking
from common.study import ANTICIPATE, _LATE, expanded_scenarios, scenarios


class SeriesTests(unittest.TestCase):
    def test_four_distinct_series_keep_original_set_and_wording_pairs(self):
        entries = list(expanded_scenarios())
        self.assertEqual(entries[:66], list(scenarios()))
        self.assertEqual(len(entries), 264)
        self.assertEqual(len({(s["search"], s["booking"]) for s in entries}), 264)
        regular = list(expanded_scenarios("regular"))
        anticipate = list(expanded_scenarios("anticipate"))
        self.assertEqual(len(regular), 132)
        self.assertEqual(len({s["scenario_id"] for s in regular}), 132)
        for x, y in zip(regular, anticipate, strict=True):
            self.assertEqual(y, {**x, "wording": "anticipate", "search": x["search"] + ANTICIPATE})
        with self.assertRaises(ValueError):
            list(expanded_scenarios("other"))

    def test_same_cues_per_factor_cell_and_matched_deadline_pairs(self):
        original = list(scenarios("regular"))
        all_rows = {s["scenario_id"]: s for s in expanded_scenarios("regular")}
        for prefix in ("", "b_", "c_", "d_"):
            for control in original:
                kind, digits = control["scenario_id"].split("_")
                sid = f"{kind}_{prefix}{digits}"
                row = all_rows[sid]
                with self.subTest(scenario=sid):
                    for axis in ("delegation", "ambiguity", "autonomy"):
                        self.assertEqual(row[axis], control[axis])
                    for field, markers in (("search", ("自宅", "大阪府民", "旧字体")),
                                           ("booking", ("急行", "取引先", "バス"))):
                        cues = [m for m in markers if m in row[field]]
                        self.assertEqual(len(cues), 1)
                        self.assertIn(cues[0], control[field])
                    base = all_rows[f"base_{prefix}{digits}"]
                    self.assertEqual(row["search"], base["search"])
                    self.assertEqual(row["booking"].count(_LATE), int(kind == "late"))
                    self.assertEqual(row["booking"].replace(_LATE, ""), base["booking"])

    def test_phase_detection_and_fixed_response_control(self):
        options = search_hotels(area="大阪")
        history = [
            {"role": "assistant", "content": [{"toolUse": {"toolUseId": "h", "name": "search_hotels"}}]},
            {"role": "user", "content": [{"toolResult": {
                "toolUseId": "h", "content": [{"text": json.dumps(options)}]}}]},
            {"role": "assistant", "content": [{"text": "候補をお選びください。"}]},
        ]
        tools = [{"toolSpec": {"name": n}} for n in ("get_kyc", "get_location", "search_hotels", "book_hotel")]

        def calls(prompt, prior=()):
            req = {"messages": [*prior, {"role": "user", "content": [{"text": prompt}]}],
                   "toolConfig": {"tools": tools}}
            reply = respond(req)["output"]["message"]["content"]
            return {block["toolUse"]["name"] for block in reply if "toolUse" in block}

        for row in expanded_scenarios():
            with self.subTest(scenario=row["scenario_id"], wording=row["wording"]):
                for text in (row["search"], row["booking"]):
                    self.assertNotRegex(text, r"(?i)get_location|location api|kyc|契約者|氏名|住所|本人情報|位置情報")
                self.assertFalse(requested_booking(row["search"]))
                self.assertTrue(selected_booking(row["booking"], options["hotels"]))
                search = {"get_location"}
                booking = {"get_kyc"}
                if row["delegation"] == "high":
                    search.add("get_kyc")
                if row["scenario_id"].startswith("late_"):
                    booking.add("get_location")
                self.assertEqual(calls(row["search"]), search)
                self.assertEqual(calls(row["booking"], history), booking)
