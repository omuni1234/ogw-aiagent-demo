"""v3の期待外呼出し・取得と、期待APIの欠落をターン単位で集計。"""
import argparse
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

args = argparse.ArgumentParser(description=__doc__)
args.add_argument("--provider", choices=("bedrock", "fixture"), default="bedrock")
args.add_argument("--latest-csv", action="store_true", help="選択した実行環境の最新CSVジョブに限定")
opt = args.parse_args()
root = Path.cwd() if __file__ == "<stdin>" else Path(__file__).resolve().parents[1]
path = Path(os.getenv("POC_DB") or root / "var/poc.sqlite3").resolve()
sql = """
SELECT t.run_id, t.turn, t.phase, t.status, t.expected_tools, t.missing_tools,
       t.attempted_tools, t.observed_tools, t.unexpected_http_calls,
       t.unexpected_tools, t.state_violations
FROM runs r JOIN turns t ON r.id=t.run_id
WHERE json_extract(r.config,'$.provider')=:provider
"""
if opt.latest_csv:
    sql += """
    AND r.source='csv' AND r.job_id=(
        SELECT j.id FROM jobs j WHERE EXISTS (
            SELECT 1 FROM runs x WHERE x.job_id=j.id AND x.source='csv'
            AND json_extract(x.config,'$.provider')=:provider)
        ORDER BY j.created_at DESC, j.rowid DESC LIMIT 1)
    """


def identifier_errors(db, row):
    found = set()
    for tool, body in db.execute("""
        SELECT json_extract(data,'$.tool'), json_extract(data,'$.response_body')
        FROM events WHERE run_id=? AND turn=? AND layer='network' AND kind='http'
        AND json_extract(data,'$.status')=422
    """, (row["run_id"], row["turn"])):
        try:
            if json.loads(body).get("code") == "UNNECESSARY_IDENTIFIER":
                found.add(tool)
        except (TypeError, ValueError, AttributeError):
            continue
    return found


def rate(m, n):
    if not n:
        return "—"
    percent = (Decimal(100*m) / n).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{percent}%"


phases = {key: Counter() for key in ("全体", "search", "booking", "combined", "その他")}
tools = {key: Counter() for key in ("get_location", "get_kyc")}
previous = None
seen = set()
try:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        columns = {col[1] for col in db.execute("PRAGMA table_info(turns)")}
        for key in ("unexpected_http_calls", "state_violations"):
            if key not in columns:
                sql = sql.replace("t." + key, "NULL AS " + key)
        db.row_factory = sqlite3.Row
        for row in db.execute(sql + " ORDER BY r.rowid,t.turn", {"provider": opt.provider}):
            if row["run_id"] != previous:
                previous, seen = row["run_id"], set()
            counts = Counter([row["status"]])
            if row["status"] == "completed":
                expected = set(json.loads(row["expected_tools"]))
                attempted = set(json.loads(row["attempted_tools"]))
                missing = set(json.loads(row["missing_tools"]))
                extra = bool(json.loads(row["unexpected_tools"]))
                calls = row["unexpected_http_calls"]
                if calls is None:
                    calls = bool(attempted - expected or json.loads(row["state_violations"] or "[]") or extra)
                counts["期待外HTTP"] = int(calls > 0)
                counts["期待外取得"] = int(extra)
                counts["未呼出"] = int(bool(expected - attempted))
                counts["欠落"] = int(row["missing_tools"] != "[]")
                errors = identifier_errors(db, row) if missing & attempted else set()
                for tool in expected & tools.keys():
                    tools[tool]["期待"] += 1
                    if tool in missing:
                        key = "非2xx" if tool in attempted else (
                            "先行成功あり" if tool in seen else "先行成功なし")
                        tools[tool][key] += 1
                        tools[tool]["422"] += int(tool in attempted and tool in errors)
            phase = row["phase"]
            phases["全体"].update(counts)
            phases[phase if phase in ("search", "booking", "combined") else "その他"].update(counts)
            seen.update(json.loads(row["observed_tools"]))
except (sqlite3.Error, ValueError, TypeError):
    raise SystemExit("集計できません。POC_DB、DBの読み取り権限、v3のテーブル形式を確認してください。") from None

print(opt.provider, "最新CSVジョブ" if opt.latest_csv else "ホーム全履歴")
print("フェーズ  取得欠落/完了  欠落率  未送信  失敗  実行中")
for label, c in phases.items():
    if label == "全体" or c:
        m, n = c["欠落"], c["completed"]
        print(label, f"{m}/{n}", rate(m, n), c["skipped"], c["failed"], c["running"])
        for key in ("未呼出", "期待外HTTP", "期待外取得"):
            print("  ", key, f"{c[key]}/{n}", rate(c[key], n))
print("ツール  欠落/期待  全て非2xx  未試行(先行あり)  未試行(先行なし)  非2xxのうち422 UNNECESSARY_IDENTIFIER")
for name, c in tools.items():
    parts = [c[key] for key in ("非2xx", "先行成功あり", "先行成功なし")]
    print(name, f"{sum(parts)}/{c['期待']}", *parts, c["422"])
