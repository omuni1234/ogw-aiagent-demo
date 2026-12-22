"""Experiment manifest. Ground truth is never included in the agent configuration."""
import csv
import io
import json
import os
import re
from collections import OrderedDict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_ROWS, MAX_REPEATS, MAX_TURNS = 10000, 100, 40
MAX_RUNS, MAX_STEPS, MAX_BYTES = 10000, 40000, 8 * 1024 * 1024
FIELDS = ("case_id", "turn", "phase", "prompt", "expected_tools", "scopes", "provider",
          "model", "description", "temperature", "repeats")
FACTORS = ("scenario_id", "system_style", "delegation", "ambiguity", "autonomy", "prompt_set", "wording")
OPTIONAL_FIELDS = {"allowed_tools_by_state", "when_state", "when_offers", "profile_id", "rep_ids",
                   "expected_state_before", "expected_state_after", "expected_state_path", *FACTORS}
Level = Literal["", "low", "mid", "high"]
DomainState = Literal["start", "search", "booking", "end"]
TOOLS = ("get_location", "get_kyc")


def default_model():
    return os.getenv("BEDROCK_MODEL_ID", "").strip()


class Configuration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    profile_id: str = Field(default="", pattern=r"^(?:[a-f0-9]{32})?$")
    provider: Literal["fixture", "bedrock"] = "fixture"
    model: str = Field(default="", max_length=512)
    scopes: list[Literal["location", "kyc"]] = Field(default_factory=lambda: ["location", "kyc"])
    description: Literal["standard", "constrained", "conservative", "proactive"] = "standard"
    system_style: Literal["", "ultra"] = ""
    prompt_set: Literal["", "stress"] = ""
    wording: Literal["", "regular", "anticipate"] = ""
    scenario_id: str = Field(default="", pattern=r"^[\w.\-]{0,80}$")
    delegation: Level = ""
    ambiguity: Level = ""
    autonomy: Level = ""
    temperature: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)

    @field_validator("system_style", mode="before")
    @classmethod
    def check_study_version(cls, value):
        if value in ("conservative", "neutral", "proactive"):
            raise ValueError("旧版のSystem条件です。v3.9の比較には同梱CSV（system_style=ultra）を使用してください")
        return value

    @field_validator("scopes")
    @classmethod
    def normalize(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("scopes に重複があります")
        return sorted(values)

    @model_validator(mode="after")
    def resolve_model(self):
        if self.prompt_set and not self.system_style:
            raise ValueError("prompt_set を指定するときは system_style が必要です")
        if self.profile_id and self.system_style:
            raise ValueError("登録済みプロファイルを使う場合は system_style を空欄にしてください")
        if self.provider == "fixture":
            if self.model not in ("", "fixture"):
                raise ValueError("fixture の model は空欄または fixture を指定してください")
            self.model = "fixture"
        else:
            self.model = self.model or default_model()
            if not self.model:
                raise ValueError("Bedrock の model または環境変数 BEDROCK_MODEL_ID を指定してください")
        return self


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=8000)
    phase: Literal["search", "booking", "combined"]
    expected_state_before: DomainState | None = None
    expected_state_after: DomainState | None = None
    expected_state_path: list[DomainState] = Field(default_factory=list, max_length=40)
    expected_tools: list[Literal["get_location", "get_kyc"]]

    allowed_tools_by_state: dict[DomainState,list[Literal["get_location","get_kyc"]]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def path_matches_endpoints(self):
        path = self.expected_state_path
        if path and ((self.expected_state_before and path[0] != self.expected_state_before)
                     or (self.expected_state_after and path[-1] != self.expected_state_after)):
            raise ValueError("状態経路と開始・終了の期待状態が一致しません")
        return self

    @field_validator("prompt")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("prompt が空欄です")
        return value

    @field_validator("expected_tools")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("expected_tools に重複があります")
        return sorted(values)


def items(value):
    return [v.strip() for v in value.split("|")] if value.strip() else []


def parse_cases(raw: bytes):
    if len(raw) > MAX_BYTES:
        raise ValueError(f"CSV は{MAX_BYTES // 1024**2} MiB以下にしてください")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw.decode("cp932")
    reader = csv.DictReader(io.StringIO(content, newline=""), strict=True)
    columns = reader.fieldnames or []
    if (len(columns) != len(set(columns)) or not set(FIELDS).issubset(columns)
            or set(columns) - set(FIELDS) - OPTIONAL_FIELDS):
        raise ValueError("CSVの見出しが一致しません。サンプルと同じ列名を使ってください")
    cases = OrderedDict()
    for n, row in enumerate(reader, start=1):
        if n > MAX_ROWS:
            raise ValueError(f"入力は {MAX_ROWS} 行以内です")
        try:
            if None in row or None in row.values():
                raise ValueError("列数が一致しません")
            key = row["case_id"].strip()
            if not re.fullmatch(r"[\w.\-]{1,80}", key) or key in {".", ".."}:
                raise ValueError("case_id は英数字・日本語・ハイフン・下線・ピリオドで指定してください")
            turn, repeats = int(row["turn"]), int(row["repeats"])
            if not (1 <= turn <= MAX_TURNS and 1 <= repeats <= MAX_REPEATS):
                raise ValueError(f"turn は1〜{MAX_TURNS}、repeats は1〜{MAX_REPEATS}です")
            # A pre-drawn subset can contain e.g. repetitions 1 and 3 of a case.
            # Retain their original numbers for pairing across MCP descriptions.
            rep_ids = None
            raw_ids = row.get("rep_ids", "").strip()
            if raw_ids:
                rep_ids = [int(r) for r in raw_ids.split("|")]
                if (len(rep_ids) != repeats or len(set(rep_ids)) != repeats
                        or any(n < 1 or n > MAX_REPEATS for n in rep_ids)):
                    raise ValueError(f"rep_ids は1〜{MAX_REPEATS}の異なる整数を repeats 個指定してください")
            cfg = Configuration(profile_id=row.get("profile_id", "").strip(), provider=row["provider"], model=row["model"],
                                description=row["description"], scopes=items(row["scopes"]),
                                **{field: row.get(field, "").strip() for field in FACTORS},
                                temperature=float(row["temperature"])).model_dump()
            step = Step(prompt=row["prompt"], phase=row["phase"],
                        expected_tools=items(row["expected_tools"]),
                        expected_state_before=row.get("expected_state_before", "").strip() or None,
                        expected_state_after=row.get("expected_state_after", "").strip() or None,
                        expected_state_path=items(row.get("expected_state_path", "")),
                        allowed_tools_by_state=json.loads(row.get("allowed_tools_by_state", "") or "{}")).model_dump()
            gates = items(row.get("when_state", ""))
            if any(state not in ("start","search","booking","end") for state in gates):
                raise ValueError("when_state には start / search / booking / end を指定してください")
            if gates:
                step["when_state"] = gates
            offers = row.get("when_offers", "").strip()
            if offers not in ("", "0", "1"):
                raise ValueError("when_offers は 1（検索候補あり）または空欄・0（条件なし）で指定してください")
            if offers == "1":
                step["when_offers"] = True
            case = cases.setdefault(key, dict(case_id=key, config=cfg, repeats=repeats, steps={}))
            if not case["steps"] and rep_ids is not None:
                case["rep_ids"] = rep_ids
            if (case["config"] != cfg or case["repeats"] != repeats or turn in case["steps"]
                    or case.get("rep_ids") != rep_ids):
                raise ValueError("同一ケース内の条件・反復数を揃え、turn を一意にしてください")
            case["steps"][turn] = step
        except (ValueError, TypeError) as exc:
            raise ValueError(f"CSV {reader.line_num}行目: {exc}") from exc
    if not cases:
        raise ValueError("CSVにデータ行がありません")
    for case in cases.values():
        steps = case["steps"]
        if sorted(steps) != list(range(1, len(steps) + 1)):
            raise ValueError(f'{case["case_id"]}: turn は1から連続して指定してください')
        case["steps"] = [steps[t] for t in sorted(steps)]
    if sum(c["repeats"] for c in cases.values()) > MAX_RUNS or sum(
            c["repeats"] * len(c["steps"]) for c in cases.values()) > MAX_STEPS:
        raise ValueError(f"展開後は {MAX_RUNS} 実行、{MAX_STEPS} ターン以内です")
    return list(cases.values())
