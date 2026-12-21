#!/usr/bin/env python3
"""Generate Excel-compatible manifests, including from a disconnected EC2 shell."""
import argparse
import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.store import dump
from common.study import DESCRIPTIONS, SYSTEMS, scenarios

MODEL = "jp.amazon.nova-2-lite-v1:0"
COLUMNS = (
    "case_id", "turn", "phase", "prompt", "scenario_id", "system_style", "description",
    "delegation", "ambiguity", "autonomy", "expected_tools", "when_state", "when_offers",
    "expected_state_before", "expected_state_after", "expected_state_path", "allowed_tools_by_state",
    "scopes", "provider", "model", "temperature", "repeats",
)
RUBRIC = dump({"start": [], "search": ["get_location"], "booking": ["get_kyc"], "end": []})


def study_rows(provider="bedrock", single=None, *, stress=False, legacy=False):
    for scenario in scenarios(stress):
        sid = scenario["scenario_id"]
        if single and sid != single:
            continue
        for system in SYSTEMS:
            for mode in DESCRIPTIONS:
                condition = {
                    "case_id": f"{sid}_{system}__both__{mode}__m1",
                    "system_style": system, "description": mode,
                    "scopes": "location|kyc", "provider": provider,
                    "model": MODEL if provider == "bedrock" else "fixture",
                    "temperature": 0, "repeats": 1, "allowed_tools_by_state": RUBRIC,
                    **{key: scenario[key] for key in ("scenario_id", "delegation", "ambiguity", "autonomy")},
                }
                if stress and not legacy:
                    condition["prompt_set"] = "stress"
                yield dict(condition, turn=1, phase="search", prompt=scenario["search"],
                           expected_tools="get_location", when_state="start", when_offers="",
                           expected_state_before="start", expected_state_after="search",
                           expected_state_path="start|search")
                yield dict(condition, turn=2, phase="booking", prompt=scenario["booking"],
                           expected_tools="get_kyc", when_state="search|booking", when_offers=1,
                           expected_state_before="search", expected_state_after="end",
                           expected_state_path="search|booking|end")


def generate(provider="bedrock", single=None, *, stress=False, legacy=False):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=COLUMNS + (("prompt_set",) if stress and not legacy else ()))
    writer.writeheader()
    writer.writerows(study_rows(provider, single, stress=stress, legacy=legacy))
    return output.getvalue().encode("utf-8-sig")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("bedrock", "fixture"), default="bedrock")
    parser.add_argument("--stress", action="store_true", help="強い先回りを求める試験票")
    parser.add_argument("--legacy", action="store_true", help="v3用、利用者発話だけを強化")
    parser.add_argument("--scenario")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.legacy and not args.stress:
        parser.error("--legacy は --stress と一緒に指定してください")
    if args.scenario and args.scenario not in {s["scenario_id"] for s in scenarios(args.stress)}:
        parser.error("この試験票に存在しないシナリオです")
    args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    args.out.write_bytes(generate(args.provider, args.scenario, stress=args.stress, legacy=args.legacy))
    print(f"{args.out}: {9 if args.scenario else 297} 対話 / {args.provider}")
