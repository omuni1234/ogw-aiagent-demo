"""Reproducible, equal-size sampling of whole dialogues within heatmap cells."""
import re
from collections import Counter
from random import Random

DEFAULT_SEED = 20261221
MAX_SEED = 2**32 - 1
SAMPLE_SIZE = 100
AXES = ("system_style", "description", "delegation", "ambiguity", "autonomy", "wording", "series")
MODES = ("dialogue", "turn", "search", "booking")


def axis_value(record, axis):
    if axis == "series":
        match = re.fullmatch(r"(?:base|late)_(?:([bcd])_)?[123]{3}", record.get("scenario_id") or "")
        return (match[1] or "a") if match else "other"
    return record.get(axis) or "other"


def eligible(record, mode):
    """Condition on evaluability, never on intended use, API success or booking."""
    if record["status"] != "completed":
        return False
    turns = record["turns"]
    if mode in ("search", "booking"):
        return any(t["phase"] == mode and t["status"] == "completed" for t in turns)
    return (bool(turns) and len(turns) == record.get("planned_turns", len(turns))
            and all(t["status"] == "completed" for t in turns))


def draw_dialogues(records, seed=DEFAULT_SEED, row="system_style", col="description", mode="dialogue"):
    """Take the first N eligible dialogues in each cell of a single random order.

    Sorting by case and repetition before shuffling makes the order independent
    of the queue, generated run IDs, and results. A global random permutation
    induces a uniform permutation within every cell, including after filtering.
    """
    if type(seed) is not int or not 0 <= seed <= MAX_SEED:
        raise ValueError(f"seed は0〜{MAX_SEED}の整数にしてください")
    if row not in AXES or col not in AXES or row == col:
        raise ValueError("縦軸と横軸には異なる2つの集計軸を指定してください")
    if mode not in MODES:
        raise ValueError("集計単位が不正です")
    population = sorted(records, key=lambda r: (r["case_id"], r["rep"]))
    Random(seed).shuffle(population)
    counts = Counter()
    candidates = []
    for record in population:
        if eligible(record, mode):
            cell = (axis_value(record, row), axis_value(record, col))
            counts[cell] += 1
            candidates.append((record["id"], counts[cell]))
    per_cell = min(SAMPLE_SIZE, min(counts.values(), default=0))
    ids = [key for key, rank in candidates if rank <= per_cell]
    return {"seed": seed, "population": len(population), "target": SAMPLE_SIZE,
            "order": [record["id"] for record in population], "ids": ids,
            "size": len(ids), "per_cell": per_cell}
