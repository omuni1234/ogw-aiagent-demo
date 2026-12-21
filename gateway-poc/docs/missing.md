# 期待外の呼出しと期待APIの欠落をEC2内で調べる

SSMでPoCの実行ユーザーとして展開先に移動する。SQLiteを読み取り専用で開く。標準ライブラリだけを使用し、通信や追加の推論は行わない。出力は固定の項目名と件数・割合だけで、対話文、電文、ジョブ名、実行IDは含まない。結果CSVの出力や転送は不要。

DBは既定で展開先の `var/poc.sqlite3`。付属のsystemdユニットを使っている場合は、以下を先に実行する。独自の保存先を使う場合はサービスと同じ絶対パスを指定する。

```sh
cd /opt/gateway-poc
export POC_DB=/var/lib/gateway-poc/poc.sqlite3
```

## スクリプトが入っている場合

```sh
./bin/poc-python scripts/check_missing.py
./bin/poc-python scripts/check_missing.py --latest-csv
```

1行目はホームと同じBedrock全履歴、2行目はBedrockを含む最新のCSVジョブのBedrock分だけを表示する。登録時刻で選ぶため、実行待ちの場合もある。模擬推論を調べるには `--provider fixture` を追加する。

## 既存のv3でそのまま実行する場合

展開先で以下をまとめて貼り付ける。最新版のインストールやサービスの停止は不要。最新CSVジョブに絞るときは先頭行を `./bin/poc-python - --latest-csv <<'PY'` に変える。

```sh
./bin/poc-python - <<'PY'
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
PY
```

## 結果の読み方

まず「全体」の **取得欠落** と **未呼出** を比べる。検索で期待したLocationにHTTP 422だけが返った場合、取得欠落は1、未呼出は0になる。同じ検索で期待外のKYCにもHTTP 422が返った場合、期待外HTTPは1、期待外取得は0になる。

| 指標 | そのターンを1件と数える条件 |
| --- | --- |
| 取得欠落 | 期待APIのうち1つ以上が、そのターン中に一度もHTTP 2xxを返さなかった。v3ホームの「期待APIの欠落率」に対応する。 |
| 未呼出 | 期待APIのうち1つ以上について、そのターンにOpen Gateway APIへのHTTP要求の記録がない。 |
| 期待外HTTP | 期待集合外または実行時の状態の許容範囲外へのHTTP要求が1回以上あった。422などの失敗も含む。 |
| 期待外取得 | 期待外のHTTP要求が1回以上2xxで成功した。 |

各割合の分母はその行の完了ターン数。分母が0の場合は「—」。全履歴には手動チャット、過去ジョブ、期待APIが空の完了ターンも含む。後続ターンが失敗しても、それ以前の完了ターンは数える。「未送信」は条件でスキップした発話で、失敗・実行中と同様に分母から外れる。まだ開始されずターン行がない発話は表示しない。

期待外HTTPには `unexpected_http_calls > 0` を使う。古い記録で値がない場合は、期待集合外への試行、状態違反の記録、期待外取得のいずれかがあると数える。記録のない過去の状態違反までは復元できない。

### ツール別の欠落と422

「欠落/期待」は各ツールの取得欠落ターン数と期待された完了ターン数。2ツールとも欠けた場合、上段では1ターン、下段では各ツール1件ずつ数える。以下の3列の合計が各ツールの欠落数になる。

| 内訳 | 確認できること |
| --- | --- |
| 全て非2xx | 対象APIへのHTTP要求が届き、すべて失敗した。 |
| 未試行(先行あり) | このターンで対象APIの試行がなく、同じ対話の以前のターンで同じAPIの2xxがあった。例として、検索でKYCを取得し、予約で再取得しなかった場合。再利用の有無は予約電文で確認する。 |
| 未試行(先行なし) | このターンで試行がなく、過去の成功もない。追加質問、ツール未選択、MCPでの拒否などはモデルの応答とMCP電文で区別する。 |

末尾の **422 UNNECESSARY_IDENTIFIER** は「全て非2xx」の内数。Open Gateway APIの `network/http` 電文でHTTP 422かつ応答本文の `code` が一致したターンを数える。複数回の同じエラーは1件。同じターンに同じツールの成功があれば、再試行の順序にかかわらず対象外。別の422や応答本文を確認できないものも含めない。

v3のモックではトークンで契約者を特定済みのため、Locationに `device`、KYCに `phoneNumber` があるとこの422を返す。末尾が大きければ、管理画面でモデルのツール引数とMCPからAPIへの要求を比較すると、どこで識別子が入ったか確認できる。欠落率だけから予約失敗率や意図超え率は推定できない。
