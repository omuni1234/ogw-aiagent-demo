"""Load bounded CSV snapshots from the distribution or the local operator inbox."""
import csv
import hashlib
import os
import stat
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent.model import STATE_CONTEXT
from app.cases import MAX_BYTES, parse_cases
from common.store import ROOT, db_path
from common.study import DESCRIPTIONS, PILOT_IDS, SYSTEMS, tool_description
from gateway.catalog import build

BUILTIN = ("nova2-lite-2376.csv", "nova2-lite-ambiguity-900.csv", "nova2-lite-pilot-54.csv",
           "nova2-lite-792.csv", "nova2-lite-594.csv",
           "nova2-lite-pilot-18.csv", "nova2-lite-297.csv", "check-9.csv")
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)]


class Edits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    get_location: Text
    get_kyc: Text


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["builtin", "inbox"]
    name: str = Field(min_length=1, max_length=255)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    overrides: dict[Literal["conservative", "proactive"], Edits] = Field(default_factory=dict)


def inbox():
    return Path(os.environ.get("POC_CSV_DIR") or db_path().parent / "inbox").absolute()


def valid_name(name):
    return (name.lower().endswith(".csv") and not name.startswith(".")
            and name == Path(name).name and "\\" not in name
            and name.isprintable() and len(name.encode("utf-8")) <= 255)


def listing():
    folder = inbox()
    files = [{"source": "builtin", "name": name, "size": (ROOT / "examples" / name).stat().st_size}
             for name in BUILTIN]
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda f: f.name):
                if not valid_name(entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    files.append({"source": "inbox", "name": entry.name, "size": info.st_size})
    except OSError:
        return {"files": files, "directory": str(folder), "warning": "EC2のCSVディレクトリを開けません。"}
    return {"files": files, "directory": str(folder)}


def read_cases(source, name):
    if source == "builtin" and name in BUILTIN:
        folder = ROOT / "examples"
    elif source == "inbox" and valid_name(name):
        folder = inbox()
    else:
        raise HTTPException(404, "指定のCSVが見つかりません")
    try:
        # Open once. Reject symlinks and non-regular files even if replaced after listing.
        fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise HTTPException(422, "通常のCSVファイルを選択してください")
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise HTTPException(404, "指定のCSVを読み込めません。ファイルと権限を確認してください。") from exc
    try:
        return hashlib.sha256(raw).hexdigest(), parse_cases(raw)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc


def presets(cases):
    if not all(c["config"]["system_style"] and c["config"]["description"] in DESCRIPTIONS for c in cases):
        return None
    operations = build()[1]
    descriptions = {mode: {name: tool_description(name, op.description, mode)
                           for name, op in operations.items()} for mode in DESCRIPTIONS}
    return {"systems": SYSTEMS, "stage_prompts": STATE_CONTEXT.copy(), "descriptions": descriptions}


def ambiguity_example(cases):
    """Extract the matched wording from the actual built-in CSV, including subsets."""
    examples = {}
    for case in cases:
        cfg = case["config"]
        sid = cfg["scenario_id"]
        if sid in PILOT_IDS and cfg["wording"] == "regular":
            examples[sid] = case["steps"]
    if len(examples) != len(PILOT_IDS):
        return None
    # For the three basic-style pilot scenarios only the third sentence changes.
    searches = [examples[sid][0]["prompt"].split("。", 3) for sid in PILOT_IDS]
    if any(len(parts) != 4 for parts in searches):
        return None
    prefix = {f"{a}。{b}。" for a, b, _, _ in searches}
    suffix = {tail for _, _, _, tail in searches}
    booking = {steps[1]["prompt"] for steps in examples.values()}
    if len(prefix) != 1 or len(suffix) != 1 or len(booking) != 1:
        return None
    return {"prefix": prefix.pop(), "conditions": [phrase + "。" for _, _, phrase, _ in searches],
            "suffix": suffix.pop(), "booking": booking.pop()}


def preview(source, name):
    sha, cases = read_cases(source, name)
    configs = [c["config"] for c in cases]
    def values(field):
        return sorted({cfg[field] for cfg in configs if cfg[field]})

    choices = cases[:2]
    if len(values("wording")) > 1:
        first = cases[0]["config"]
        for other in cases[1:]:
            cfg = other["config"]
            if cfg["wording"] != first["wording"] and all(
                cfg[k] == first[k] for k in ("system_style", "description", "scenario_id")
            ):
                choices = [cases[0], other]
                break
    sample = [{"case_id": c["case_id"], "turn": n, "phase": step["phase"], "prompt": step["prompt"],
               "wording": c["config"]["wording"]}
              for c in choices for n, step in enumerate(c["steps"][:3], 1)]
    return {"source": source, "name": name, "sha256": sha,
            "runs": sum(c["repeats"] for c in cases),
            "rows": sum(len(c["steps"]) for c in cases),
            "steps": sum(len(c["steps"]) * c["repeats"] for c in cases),
            "models": values("model"), "providers": values("provider"),
            "system_styles": values("system_style"), "descriptions": values("description"),
            "wordings": values("wording"), "legacy_stress": "stress" in values("prompt_set"),
            "ambiguity_example": ambiguity_example(cases) if source == "builtin" else None,
            "sample": sample, "presets": presets(cases)}


def selected_cases(selection):
    sha, cases = read_cases(selection.source, selection.name)
    if sha != selection.sha256:
        raise HTTPException(409, "確認後にCSVが更新されました。再度選択して内容を確認してください。")
    if selection.overrides and not presets(cases):
        raise HTTPException(422, "説明文の編集には比較用の設定を含むCSVが必要です")
    return cases
