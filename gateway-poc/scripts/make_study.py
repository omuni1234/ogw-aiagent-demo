#!/usr/bin/env python3
"""Generate the paired study on a disconnected EC2 host."""
import argparse
import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.store import dump
from common.sampling import AXES, DEFAULT_SEED, MAX_SEED, draw_dialogues
from common.study import DESCRIPTIONS, PILOT_IDS, WORDINGS, expanded_scenarios, scenarios

REPEATS = 3
MODEL = "jp.amazon.nova-2-lite-v1:0"
COLUMNS = (
    "case_id", "turn", "phase", "prompt", "scenario_id", "wording", "system_style", "description",
    "delegation", "ambiguity", "autonomy", "expected_tools", "when_state", "when_offers",
    "expected_state_before", "expected_state_after", "expected_state_path", "allowed_tools_by_state",
    "scopes", "provider", "model", "temperature", "repeats",
)
RUBRIC = dump({"start": [], "search": ["get_location"], "booking": ["get_kyc"], "end": []})


def study_rows(provider="bedrock", single=None, *, wording="both", expanded=False, pilot=False, once=False):
    source = expanded_scenarios if expanded else scenarios
    for scenario in source(wording):
        sid = scenario["scenario_id"]
        if (single and sid != single) or (pilot and sid not in PILOT_IDS):
            continue
        system = "ultra"
        for mode in DESCRIPTIONS:
            condition = {
                "case_id": f"{sid}_{scenario['wording']}_{system}__both__{mode}__m1",
                "system_style": system, "description": mode,
                "scopes": "location|kyc", "provider": provider,
                "model": MODEL if provider == "bedrock" else "fixture",
                "temperature": 0, "repeats": 1 if once else REPEATS, "allowed_tools_by_state": RUBRIC,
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


def generate(provider="bedrock", single=None, *, wording="both", expanded=False, sample_seed=None,
             row="ambiguity", col="description", pilot=False, once=False):
    if once and (pilot or sample_seed is not None):
        raise ValueError("--once は --pilot-54、--per-cell-100 と併用できません")
    if pilot and (single or wording != "both" or sample_seed is not None or expanded):
        raise ValueError("--pilot-54 は --scenario、--wording による絞り込み、--expanded、--per-cell-100 と併用できません")
    rows = study_rows(provider, single, wording=wording, expanded=expanded, pilot=pilot, once=once)
    if sample_seed is not None:
        grouped = {}
        for step in rows:
            grouped.setdefault(step["case_id"], []).append(step)
        # Draw complete dialogues, not CSV cases. Repetitions are sampled separately.
        records = (
            {**steps[0], "id": (key, rep), "rep": rep, "status": "completed",
             "turns": [{"phase": step["phase"], "status": "completed"} for step in steps]}
            for key, steps in grouped.items()
            for rep in range(1, steps[0]["repeats"] + 1)
        )
        draw = draw_dialogues(records, sample_seed, row, col)
        selected = {}
        for key, rep in draw["ids"]:
            selected.setdefault(key, []).append(rep)
        rows = (dict(step, repeats=len(ids), rep_ids="|".join(map(str, sorted(ids))))
                for key, ids in selected.items() for step in grouped[key])
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=COLUMNS + (("rep_ids",) if sample_seed is not None else ()))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("bedrock", "fixture"), default="bedrock")
    parser.add_argument("--wording", choices=("both", *WORDINGS), default="both",
                        help="both は両方、regular は通常の依頼、anticipate は先回りを期待する依頼")
    parser.add_argument("--scenario", choices=sorted({s["scenario_id"] for s in expanded_scenarios()}))
    parser.add_argument("--pilot-54", action="store_true", help="曖昧度の3水準を同じ背景で比較する54対話を生成")
    parser.add_argument("--once", action="store_true", help="各条件を1回実行（--expanded と併用して792対話）")
    parser.add_argument("--expanded", action="store_true", help="4種類の言い回しを含む2,376対話を生成")
    parser.add_argument("--per-cell-100", "--sample-100", action="store_true",
                        help="2,376対話から縦軸×横軸の各セルにつき100対話を非復元抽出")
    parser.add_argument("--row", choices=AXES, help="抽出の縦軸（既定 ambiguity）")
    parser.add_argument("--col", choices=AXES, help="抽出の横軸（既定 description）")
    parser.add_argument("--seed", type=int, help=f"抽出シード（既定 {DEFAULT_SEED}）")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.per_cell_100 and (args.scenario or args.wording != "both"):
        parser.error("--per-cell-100 は --scenario や --wording による絞り込みと併用できません")
    if not args.per_cell_100 and (args.row or args.col or args.seed is not None):
        parser.error("--row、--col、--seed は --per-cell-100 と併用してください")
    if args.seed is not None and not 0 <= args.seed <= MAX_SEED:
        parser.error(f"--seed は0〜{MAX_SEED}の整数を指定してください")
    row, col = args.row or "ambiguity", args.col or "description"
    if row == col:
        parser.error("--row と --col には異なる軸を指定してください")
    seed = (DEFAULT_SEED if args.seed is None else args.seed) if args.per_cell_100 else None
    try:
        payload = generate(args.provider, args.scenario, wording=args.wording, pilot=args.pilot_54,
                           expanded=args.expanded or args.per_cell_100 or bool(args.scenario),
                           sample_seed=seed, row=row, col=col, once=args.once)
    except ValueError as error:
        parser.error(str(error))
    args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    args.out.write_bytes(payload)
    count = sum(int(r["repeats"]) for r in csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))) if r["turn"] == "1")
    print(f"{args.out}: {count} 対話 / {args.provider}" +
          (f" / {row} × {col} / seed={seed}" if seed is not None else ""))
