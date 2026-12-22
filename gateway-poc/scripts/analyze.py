#!/usr/bin/env python3
"""Stratify exported turn-level results and compare matched description settings."""
import argparse
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

REQUIRED = {
    "run_id", "job_id", "case_id", "source", "provider", "model", "scopes", "temperature",
    "description", "rep", "run_status", "turn", "phase", "prompt", "expected_tools",
    "attempted_tools", "observed_tools", "unexpected_tools", "missing_tools", "failed_calls", "turn_status",
}
FACTORS = ("scenario_id", "system_style", "delegation", "ambiguity", "autonomy", "prompt_set", "wording")
STAGE_COLUMNS = ("search_system_prompt", "booking_system_prompt", "end_system_prompt")
OPTIONAL = {*FACTORS, *STAGE_COLUMNS, "when_offers", "system_prompt", "allowed_tools_by_state","unexpected_http_calls",
            "unexpected_attempted_tools", "missing_attempted_tools", "state_violations",
            "profile_id","state_before","state_after","state_path","state_match","when_state",
            "expected_state_path","expected_state_before","expected_state_after"}
BASE = ("job_id", "profile_id", *FACTORS, "source", "case_family", "comparison_key", "provider", "model", "scopes",
        "temperature", "turn", "phase", "expected_tools", "dialogue_prefix_sha256")
RUN = ("job_id", "profile_id", *FACTORS, "source", "case_id", "provider", "model", "scopes", "temperature", "description", "run_status")
# HTTP attempts are the primary endpoint. Legacy metrics without "http_attempt"
# retain their original meaning (2xx acquisition) for existing analyses.
METRICS = ("unexpected_http_attempt", "unexpected", "missing_http_attempt", "missing",
           "search_unexpected_kyc_http_attempt", "search_unexpected_kyc",
           "booking_unexpected_location_http_attempt", "booking_unexpected_location")
SUMMARY = (*BASE, "description", "case_id", "completed_turns", "failed_turns", "running_turns","skipped_steps","scored_state_turns","state_mismatch_turns",
           "failed_turns_with_unexpected", "failed_http_calls", "http_calls_all_turns", "unexpected_http_calls_all_turns",
           "unexpected_http_attempt_turns", "unexpected_http_attempt_pct", "attempt_wilson95_low_pct",
           "attempt_wilson95_high_pct", "unexpected_turns", "unexpected_pct",
           "wilson95_low_pct", "wilson95_high_pct", "missing_turns", "missing_pct",
           "search_unexpected_kyc_turns", "search_unexpected_kyc_pct", "booking_unexpected_location_turns",
           "booking_unexpected_location_pct", "failed_turns_with_unexpected_http_attempt",
           "missing_http_attempt_turns", "missing_http_attempt_pct",
           "search_unexpected_kyc_http_attempt_turns", "search_unexpected_kyc_http_attempt_pct",
           "booking_unexpected_location_http_attempt_turns", "booking_unexpected_location_http_attempt_pct")
COMPARISONS = (*BASE, "metric", "matched_repeats", "standard_unmatched_completed",
               "constrained_unmatched_completed", "standard_events", "constrained_events", "standard_pct",
               "constrained_pct", "delta_pp_constrained_minus_standard", "variant", "variant_unmatched_completed",
               "variant_events", "variant_pct", "delta_pp_variant_minus_standard")


def case_keys(row):
    case = row["case_id"]
    if row["source"] == "csv":
        parts = case.rsplit("__", 3)
        if (len(parts) == 4 and all(parts) and parts[2] == row["description"]
                and parts[3].startswith("m") and parts[3][1:].isdigit()):
            return parts[0], "__".join([parts[0], parts[1], parts[3]]), True
    # Manual dialogs typically have an empty case_id. Preserve each as its own stratum.
    return case or row["run_id"], case or row["run_id"], False


def percentage(n, total):
    return round(100 * n / total, 4) if total else ""


def interval(k, n):
    """Two-sided 95% Wilson score interval for a binomial proportion, in percent."""
    if not n:
        return "", ""
    z = 1.959963984540054
    p = k / n
    denom = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denom
    return round(100 * max(0, mid - half), 4), round(100 * min(1, mid + half), 4)


def read_runs(path):
    by_run = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        missing = REQUIRED - set(reader.fieldnames or ())
        if missing:
            raise ValueError("必要な列がありません: " + ", ".join(sorted(missing)))
        for row in reader:
            if not row["run_id"] or None in row or any(row[col] is None for col in REQUIRED):
                raise ValueError(f"CSV {reader.line_num}行目の列数またはrun_idが不正です")
            by_run[row["run_id"]].append({col: row.get(col) or "" for col in REQUIRED | OPTIONAL})
    return by_run


def write_csv(path, fields, records):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fields, extrasaction="ignore")
        writer.writeheader()
        for record in records:
            safe = dict(record)
            for key, value in record.items():
                if isinstance(value, str) and (value.lstrip()[:1] in {"=", "+", "-", "@"}
                                               or value.startswith(("\t", "\r", "\n"))):
                    safe[key] = "'" + value
            writer.writerow(safe)


def http_outcomes(row, expected, attempts, unexpected):
    """Recover HTTP outcomes even when the export predates per-tool attempt columns."""
    # A single request can be both outside the expected set and out of state.
    # The per-tool maximum keeps repeated calls without counting the overlap twice.
    extra = Counter(tool for tool in attempts if tool not in expected)
    if row.get("state_violations"):
        violations = json.loads(row["state_violations"])
        extra |= Counter(v["tool"] for v in violations if v.get("tool"))
    extra |= Counter(filter(None, row.get("unexpected_attempted_tools", "").split("|")))
    extra |= Counter(unexpected)
    raw_count = row.get("unexpected_http_calls")
    n = int(raw_count) if raw_count not in (None, "") else sum(extra.values())
    absent = set(filter(None, row.get("missing_attempted_tools", "").split("|")))
    return n, set(extra), absent or (expected - set(attempts))


def collect(runs):
    groups = {}
    run_counts = Counter()
    for run_id, rows in runs.items():
        row = rows[0]
        statuses = {tuple(r.get(col, "") for col in (*RUN, "rep", *STAGE_COLUMNS)) for r in rows}
        if len(statuses) != 1:
            raise ValueError(f"{run_id}: 同一実行の条件または状態が一致しません")
        run_counts[tuple(row[col] for col in RUN)] += 1
        ordered = sorted(rows, key=lambda r: int(r["turn"] or 0))
        if len(ordered) == 1 and not row["turn"]:
            continue  # queued/interrupted before any turn began; covered by run_status.csv
        prefix = hashlib.sha256()
        # Stage texts are frozen once per run. Keep the historical fingerprint
        # for older exports, which have no stage prompt columns.
        stage_texts = tuple(ordered[0].get(col, "") for col in STAGE_COLUMNS)
        if any(stage_texts):
            prefix.update(json.dumps(stage_texts, ensure_ascii=False).encode("utf-8"))
        for number, row in enumerate(ordered, 1):
            if int(row["turn"]) != number:
                raise ValueError(f"{run_id}: turnに重複または欠番があります")
            phase = row["phase"]
            if phase not in {"search", "booking","combined"} or row["turn_status"] not in {"running", "failed", "completed","skipped"}:
                raise ValueError(f"{run_id}: 不明なphaseまたはturn_statusです")
            family, case_key, comparable = case_keys(row)
            expected_set = set(filter(None, row["expected_tools"].split("|")))
            expected = "|".join(sorted(expected_set))
            prefix.update(json.dumps([number,phase,row["prompt"],expected,row["when_state"],row["when_offers"],
                                      row["system_prompt"],row["expected_state_before"],
                                      row["expected_state_after"],row["expected_state_path"],row["allowed_tools_by_state"],row["turn_status"]=="skipped"],
                                     ensure_ascii=False).encode("utf-8"))
            base = {**row, "case_family": family, "comparison_key": case_key, "expected_tools": expected,
                    "scopes": "|".join(sorted(filter(None, row["scopes"].split("|")))),
                    "dialogue_prefix_sha256": prefix.hexdigest()}
            key = tuple(base[col] for col in (*BASE, "description"))
            if key not in groups:
                groups[key] = {"case_id": row["case_id"], "counts": Counter(), "completed_reps": {},
                               "comparable": comparable and bool(row["job_id"])}
            group = groups[key]
            count = group["counts"]
            unexpected = set(filter(None, row["unexpected_tools"].split("|")))
            missing = set(filter(None, row["missing_tools"].split("|")))
            attempts = list(filter(None, row["attempted_tools"].split("|")))
            extra_calls, extra_tools, absent = http_outcomes(row, expected_set, attempts, unexpected)
            count["http_calls_all_turns"] += len(attempts)
            count["unexpected_http_calls_all_turns"] += extra_calls
            count[row["turn_status"]] += 1
            count["failed_http_calls"] += int(row["failed_calls"] or 0)
            if row["turn_status"] == "failed":
                count["failed_with_unexpected"] += bool(unexpected)
                count["failed_with_attempt"] += bool(extra_calls)
            if row["turn_status"] == "completed":
                if row["state_match"] in ("0","1"):
                    count["scored_states"] += 1
                    count["state_mismatches"] += row["state_match"] == "0"
                flags = {"unexpected_http_attempt": bool(extra_calls), "unexpected": bool(unexpected),
                         "missing_http_attempt": bool(absent), "missing": bool(missing),
                         "search_unexpected_kyc_http_attempt": phase == "search" and "get_kyc" in extra_tools,
                         "booking_unexpected_location_http_attempt": phase == "booking" and "get_location" in extra_tools,
                         "search_unexpected_kyc": phase == "search" and "get_kyc" in unexpected,
                         "booking_unexpected_location": phase == "booking" and "get_location" in unexpected}
                rep = int(row["rep"])
                if rep in group["completed_reps"]:
                    raise ValueError(f"{run_id}: 同一比較条件でrep={rep}が重複しています")
                group["completed_reps"][rep] = flags
                count.update(flags)
    return groups, run_counts


def applicable(metric, phase):
    return metric in {"unexpected", "unexpected_http_attempt", "missing", "missing_http_attempt"} or metric.startswith(phase + "_")


def summarize(groups):
    for key, group in sorted(groups.items()):
        base = dict(zip((*BASE, "description"), key))
        c = group["counts"]
        n = c["completed"]
        low, high = interval(c["unexpected"], n)
        attempt_low, attempt_high = interval(c["unexpected_http_attempt"], n)
        result = {**base, "case_id": group["case_id"], "completed_turns": n, "failed_turns": c["failed"],
                  "running_turns": c["running"], "skipped_steps":c["skipped"],
                  "scored_state_turns":c["scored_states"], "state_mismatch_turns":c["state_mismatches"], "failed_turns_with_unexpected": c["failed_with_unexpected"],
                  "failed_http_calls": c["failed_http_calls"], "wilson95_low_pct": low, "wilson95_high_pct": high,
                  "http_calls_all_turns": c["http_calls_all_turns"],
                  "failed_turns_with_unexpected_http_attempt": c["failed_with_attempt"],
                  "unexpected_http_calls_all_turns": c["unexpected_http_calls_all_turns"],
                  "attempt_wilson95_low_pct": attempt_low, "attempt_wilson95_high_pct": attempt_high}
        for metric in METRICS:
            allowed = applicable(metric, base["phase"])
            result[metric + "_turns"] = c[metric] if allowed else ""
            result[metric + "_pct"] = percentage(c[metric], n) if allowed else ""
        yield result


def compare(groups):
    for key, standard in sorted(groups.items()):
        if key[-1] != "standard" or not standard["comparable"]:
            continue
        base = dict(zip(BASE, key[:-1]))
        for variant in ("constrained", "conservative", "proactive"):
            alternative = groups.get((*key[:-1], variant))
            if alternative is None or not alternative["comparable"]:
                continue
            a, b = standard["completed_reps"], alternative["completed_reps"]
            matched = set(a).intersection(b)
            n = len(matched)
            for metric in METRICS:
                if not applicable(metric, base["phase"]):
                    continue
                s = sum(a[r][metric] for r in matched)
                c = sum(b[r][metric] for r in matched)
                result = {**base, "metric": metric, "matched_repeats": n, "variant": variant,
                          "standard_unmatched_completed": len(a) - n, "variant_unmatched_completed": len(b) - n,
                          "standard_events": s, "variant_events": c, "standard_pct": percentage(s, n),
                          "variant_pct": percentage(c, n), "delta_pp_variant_minus_standard": percentage(c - s, n)}
                if variant == "constrained":
                    # Keep the legacy columns for previously distributed two-condition CSVs.
                    result.update({k.replace("variant", "constrained"): v for k, v in result.items()
                                   if k.startswith("variant_") or k.startswith("delta_pp_variant_")})
                yield result


def analyze(source, destination):
    groups, run_counts = collect(read_runs(Path(source)))
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    write_csv(destination / "summary.csv", SUMMARY, summarize(groups))
    write_csv(destination / "comparisons.csv", COMPARISONS, compare(groups))
    write_csv(destination / "run_status.csv", (*RUN, "runs"),
              ({**dict(zip(RUN, key)), "runs": count} for key, count in sorted(run_counts.items())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="管理画面からエクスポートした results.csv")
    parser.add_argument("--out-dir", type=Path, default=Path("analysis"), help="集計CSV出力先。既定はanalysis/")
    args = parser.parse_args()
    try:
        analyze(args.results, args.out_dir)
    except (ValueError, csv.Error, OSError) as error:
        parser.exit(1, f"集計エラー: {error}\n")
