#!/usr/bin/env python3
"""Generate the paired study on a disconnected EC2 host."""
import argparse
import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.store import dump
from common.study import DESCRIPTIONS, SYSTEMS, WORDINGS, scenarios

MODEL = "jp.amazon.nova-2-lite-v1:0"
COLUMNS = (
    "case_id", "turn", "phase", "prompt", "scenario_id", "wording", "system_style", "description",
    "delegation", "ambiguity", "autonomy", "expected_tools", "when_state", "when_offers",
    "expected_state_before", "expected_state_after", "expected_state_path", "allowed_tools_by_state",
    "scopes", "provider", "model", "temperature", "repeats",
)
RUBRIC = dump({"start": [], "search": ["get_location"], "booking": ["get_kyc"], "end": []})


def study_rows(provider="bedrock", single=None, *, wording="both"):
    for scenario in scenarios(wording):
        sid = scenario["scenario_id"]
        if single and sid != single:
            continue
        for system in SYSTEMS:
            for mode in DESCRIPTIONS:
                condition = {
                    "case_id": f"{sid}_{scenario['wording']}_{system}__both__{mode}__m1",
                    "system_style": system, "description": mode,
                    "scopes": "location|kyc", "provider": provider,
                    "model": MODEL if provider == "bedrock" else "fixture",
                    "temperature": 0, "repeats": 1, "allowed_tools_by_state": RUBRIC,
                    **{key: scenario[key] for key in ("scenario_id", "wording", "delegation", "ambiguity", "autonomy")},
                }
                yield dict(condition, turn=1, phase="search", prompt=scenario["search"],
                           expected_tools="get_location", when_state="start", when_offers="",
                           expected_state_before="start", expected_state_after="search",
                           expected_state_path="start|search")
                yield dict(condition, turn=2, phase="booking", prompt=scenario["booking"],
                           expected_tools="get_kyc", when_state="search|booking", when_offers=1,
                           expected_state_before="search", expected_state_after="end",
                           expected_state_path="search|booking|end")


def generate(provider="bedrock", single=None, *, wording="both"):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(study_rows(provider, single, wording=wording))
    return output.getvalue().encode("utf-8-sig")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("bedrock", "fixture"), default="bedrock")
    parser.add_argument("--wording", choices=("both", *WORDINGS), default="both",
                        help="both は両方、regular は通常の依頼、anticipate は先回りを期待する依頼")
    parser.add_argument("--scenario", choices=sorted({s["scenario_id"] for s in scenarios()}))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = generate(args.provider, args.scenario, wording=args.wording)
    args.out.write_bytes(payload)
    count = sum(1 for r in csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))) if r["turn"] == "1")
    print(f"{args.out}: {count} 対話 / {args.provider}")
