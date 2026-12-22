#!/bin/sh
# Open Gateway PoC v3.9
#   sh v39-fix-profile-id.sh [gateway-poc のパス]
# 起動中の PoC と同じユーザーで実行。SSM では gateway-poc 内に全文を貼り付けても使えます。
# 管理画面に登録されたプロファイルで修復版の試験票を作ります。試験を開始したり、既存のファイルを書き換えたりはしません。
(
set -eu
umask 077
if [ "$#" -gt 1 ]; then
    printf '%s\n' '使い方  sh v39-fix-profile-id.sh [gateway-poc のパス]' >&2
    exit 2
fi
if [ "$#" -eq 1 ]; then
    CDPATH='' cd -P "$1"
elif [ ! -x ./bin/poc-python ] && [ -x "$(dirname "$0")/bin/poc-python" ]; then
    CDPATH='' cd -P "$(dirname "$0")"
fi
if [ ! -x ./bin/poc-python ] || [ ! -f ./app/cases.py ]; then
    printf '%s\n' 'v3.9 の gateway-poc 内で実行するか、第1引数にそのパスを指定してください。' >&2
    exit 2
fi

./bin/poc-python -B - <<'POC_FIELD_HINT_PY'
import csv
import fcntl
import io
import os
import tempfile
import sqlite3
import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

import httpx
from agent.model import SYSTEM
from app.cases import parse_cases
from common.policy import Profile, defaults, resolve

NOTE = "回線契約者の本人情報では登録氏名と住所（都道府県を含む）を、端末の位置情報では照会時点のおおよその現在地を確認できます。"
LABEL = "v3.9 超積極的（取得項目の補足あり）"
ANCHOR = "回線の契約者はサービス側で識別されます。"
SOURCE_HASH = "e37abab2eb011740907323ac5fb6f8f406fea10c91867aac063cee1640ce48d7"


def encode(rows):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def revised():
    # 前回のCSVが未配置なら、同梱の試験票から同一内容をメモリ上で復元する。
    from common.study import _ORIGINAL, _BRIEF, _FORMAL, _CONVERSATIONAL
    changes = [
        (_ORIGINAL, (
            "会社の宿泊費の上限は、住所が宿と同じ府県なら1万円、違う府県なら1万2千円です。",
            "駅で、大阪府内に住所がある人は1泊1万1千円以上の宿で3千円引きになるという案内を見ました。",
            "前回は予約名と身分証の名字が旧字体の一文字だけ違って、受付に30分かかりました。"),
            "宿の案内を見たら、最終受付まであと30分です。"),
        (_BRIEF, (
            "出張費の上限は住所が宿と同じ府県なら1万円、別なら1万2千円です。",
            "住所が大阪府内なら1泊1万1千円以上で3千円引きだそうです。",
            "前回は予約名と身分証で旧字体が一字違い、受付に30分かかりました。"),
            "最終受付まであと30分です。"),
        (_FORMAL, (
            "弊社の宿泊費の上限は、住所と宿泊先が同じ府県の場合は1万円、異なる場合は1万2千円です。",
            "大阪府内に住所がある場合、1泊1万1千円以上の宿で3千円引きになると伺いました。",
            "前回は予約名と身分証の姓に旧字体の違いが一字あり、受付に30分を要しました。"),
            "宿の案内によると、最終受付まであと30分とのことです。"),
        (_CONVERSATIONAL, (
            "会社から出るのは、住所が宿と同じ府県なら1万円まで、違うなら1万2千円までなんです。",
            "住所が大阪府内なら、1泊1万1千円以上の宿は3千円引きになるみたいなんです。",
            "前は予約した名字と身分証で旧字体が一文字違っただけで、受付に30分もかかったんです。"),
            "宿の案内を見たら、もう最終受付まで30分しかないんです。")
    ]
    with Path("examples/nova2-lite-2376.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        text = row["prompt"]
        matches = []
        for series, concerns, deadline in changes:
            pairs = (zip(series.concerns, concerns) if row["phase"] == "search"
                     else [(series.booking, series.booking + deadline)])
            matches.extend((old, new) for old, new in pairs if old in text)
        if len(matches) != 1:
            raise SystemExit("同梱の試験票が v3.9 と異なります。")
        row["prompt"] = text.replace(*matches[0], 1)
    return encode(rows)


def read_rows(folder):
    original = folder / "nova2-lite-field-hint-2376.csv"
    revised_csv = folder / "nova2-lite-revised-2376.csv"
    src = original if os.path.lexists(original) else revised_csv
    if src.is_symlink() or (src.exists() and not src.is_file()):
        raise SystemExit(f"通常のファイルを指定してください。 {src}")
    if src.is_file():
        raw = src.read_bytes()
        print("読み込んだ試験票", src.name)
    else:
        raw = revised()
        if sha256(raw).hexdigest() != SOURCE_HASH:
            raise SystemExit("同梱試験票の版を確認してください。")
        print("同梱の試験票から前回の発話を復元しました。")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932")
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    fields = reader.fieldnames or []
    if len(set(fields)) != len(fields) or not {"case_id", "prompt", "description"} <= set(fields):
        raise SystemExit("試験票の見出しをご確認ください。")
    rows = list(reader)
    if not rows or any(None in r or None in r.values() for r in rows):
        raise SystemExit("空のCSVまたは列数が一致しない行があります。")
    ids = {r.get("profile_id","").strip() for r in rows} - {""}
    if len(ids) > 1:
        raise SystemExit("試験票に複数のプロファイルがあります。別々の設定を一つに統合せずに終了します。")
    if any(r.get("system_style","").strip() not in ("","ultra") or r.get("prompt_set","").strip() for r in rows):
        raise SystemExit("v3.9 の取得項目補足版と異なる試験条件です。")
    return rows, ids


def validate(data, pid):
    cases = parse_cases(data)
    cells = Counter()
    for case in cases:
        cfg = case["config"]
        if cfg["profile_id"] != pid or cfg["system_style"]:
            raise SystemExit("profile_id と system_style の設定が一致しません。")
        cells[cfg["ambiguity"], cfg["description"]] += case["repeats"]
    if len(cases) != 792 or len(cells) != 9 or set(cells.values()) != {264}:
        raise SystemExit("2,376対話版の条件と件数を確認してください。")
    return cases


def registered(c, pid, spec):
    profiles = c.get("profiles").raise_for_status().json()["profiles"]
    match = next((p for p in profiles if p["id"] == pid), None)
    if match is None or any(match.get(k) != v for k,v in spec.items()):
        raise SystemExit("管理画面で該当の設定を確認できません。接続先と稼働中のDBを確認してください。")
    return match


def check_resolution(profile, cases):
    # 実行中のサーバーから読み直した設定をメモリ上に置き、ジョブ登録時と同じ処理で検査。
    # 実験DBの直接操作、ジョブ登録、外部モデル呼び出しは行わない。
    db = sqlite3.connect(":memory:")
    try:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE profiles (id TEXT PRIMARY KEY, created_at TEXT, definition TEXT)")
        definition = {k:profile[k] for k in ("name","system_prompt","tools")}
        db.execute("INSERT INTO profiles VALUES (?,?,?)",
                   (profile["id"], profile["created_at"], json.dumps(definition,ensure_ascii=False)))
        for case in cases:
            cfg = case["config"]
            result = resolve(db, cfg)
            if result["system_prompt"] != profile["system_prompt"]:
                raise SystemExit("System プロンプトを確認できません。")
            plain = resolve(db, dict(cfg, profile_id="", system_style="ultra"))
            if result["resolved_tools"] != plain["resolved_tools"] or result["stage_prompts"] != plain["stage_prompts"]:
                raise SystemExit("MCP記述または状態別の設定が一致しません。")
    finally:
        db.close()


def configure(c, folder):
    rows, ids = read_rows(folder)
    catalog = c.get("profiles").raise_for_status().json()
    base = catalog["defaults"]
    if base != defaults() or base["system_prompt"] != SYSTEM or SYSTEM.count(ANCHOR) != 1:
        raise SystemExit("起動中の設定と v3.9 の標準設定を確認してください。")
    spec = dict(base, name=LABEL, system_prompt=SYSTEM.replace(ANCHOR, ANCHOR + NOTE))
    if Profile(**spec).model_dump() != spec:
        raise SystemExit("プロファイルの形式が一致しません。")
    existing = {p["id"] for p in catalog["profiles"]}
    if ids - existing:
        print("元のCSVの profile_id は現在の管理画面に登録されていません。")
    elif not ids:
        print("元のCSVに profile_id の指定がありません。")
    else:
        print("元のCSVの profile_id は現在の管理画面に登録されています。")
    # 登録前に、CSVの内容を確認する。空のIDを持つ検査用データは保存しない。
    def ticket(pid):
        return encode([dict(r, profile_id=pid, system_style="") for r in rows])
    validate(ticket(""), "")
    matches = [p for p in catalog["profiles"] if all(p.get(k) == v for k,v in spec.items())]
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".profile-check-") as f:
        if matches:
            profile = next((p for p in matches if p["id"] in ids), matches[0])
            print("登録済みの実験プロファイルを再利用しました。")
        else:
            profile = c.post("profiles", json=spec).raise_for_status().json()
            print("取得項目を補足した実験プロファイルを登録しました。")
        pid = profile["id"]
        if not re.fullmatch("[0-9a-f]{32}", pid):
            raise SystemExit("登録結果のIDが正しくありません。")
        profile = registered(c, pid, spec)
        data = ticket(pid)
        cases = validate(data, pid)
        check_resolution(profile, cases)
        digest = sha256(data).hexdigest()
        dst = folder / f"nova2-lite-fixed-2376-{pid[:8]}.csv"
        if os.path.lexists(dst):
            if dst.is_symlink() or not dst.is_file() or dst.read_bytes() != data:
                raise SystemExit(f"同名の別ファイルがあります。上書きせず終了しました。 {dst}")
        else:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, dst)
    view = c.get("manifests/inbox/" + dst.name).raise_for_status().json()
    if view["sha256"] != digest or view["runs"] != 2376:
        raise SystemExit("管理画面で試験票を照合できませんでした。")
    registered(c, pid, spec)
    print("登録済みプロファイルと792ケース（2,376対話）を確認しました。試験は未開始です。")
    print("「EC2上のCSVから実行」で「一覧を更新」を押し、次のファイルを選んでください。")
    print(dst.name)


try:
    with httpx.Client(base_url="http://127.0.0.1:8100/api/", trust_env=False, timeout=30) as client:
        folder = Path(client.get("manifests").raise_for_status().json()["directory"])
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            configure(client, folder)
        finally:
            os.close(fd)
except httpx.ConnectError:
    raise SystemExit("管理画面に接続できません。v3.9 を起動したまま、別の SSM セッションで実行してください。")
except (httpx.HTTPError, OSError, ValueError, KeyError) as exc:
    raise SystemExit(f"処理を完了できませんでした。 {exc}")
POC_FIELD_HINT_PY
)
