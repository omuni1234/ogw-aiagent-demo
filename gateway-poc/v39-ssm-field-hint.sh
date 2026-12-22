#!/bin/sh
# Open Gateway PoC v3.9
#   sh v39-ssm-field-hint.sh [gateway-poc のパス]
# 起動中の PoC と同じユーザーで実行。SSM では gateway-poc 内に全文を貼り付けても使えます。
# プロファイルと試験票を用意します。試験を開始したり、既存のファイルを書き換えたりはしません。
(
set -eu
umask 077
if [ "$#" -gt 1 ]; then
    printf '%s\n' '使い方  sh v39-ssm-field-hint.sh [gateway-poc のパス]' >&2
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
from collections import Counter
from hashlib import sha256
from pathlib import Path

import httpx
from agent.model import SYSTEM
from app.cases import parse_cases
from common.policy import Profile, defaults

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


def configure(c, folder):
    src = folder / "nova2-lite-revised-2376.csv"
    dst = folder / "nova2-lite-field-hint-2376.csv"
    if src.is_symlink() or (src.exists() and not src.is_file()):
        raise SystemExit(f"元の試験票が通常のファイルではありません。 {src}")
    raw = src.read_bytes() if src.exists() else revised()
    if sha256(raw).hexdigest() != SOURCE_HASH:
        raise SystemExit("前回の配布CSVと内容が異なるため、変更せずに終了しました。")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    catalog = c.get("profiles").raise_for_status().json()
    base = catalog["defaults"]
    if base != defaults() or base["system_prompt"] != SYSTEM or SYSTEM.count(ANCHOR) != 1:
        raise SystemExit("起動中の設定と v3.9 の標準設定を確認してください。")
    spec = dict(base, name=LABEL, system_prompt=SYSTEM.replace(ANCHOR, ANCHOR + NOTE))
    if Profile(**spec).model_dump() != spec:
        raise SystemExit("プロファイルの形式が一致しません。")
    matches = [p for p in catalog["profiles"] if all(p.get(k) == v for k, v in spec.items())]

    def ticket(pid):
        return encode([dict(row, profile_id=pid, system_style="") for row in rows])

    cases = parse_cases(ticket("0" * 32))
    cells = Counter()
    for case in cases:
        cfg = case["config"]
        cells[cfg["ambiguity"], cfg["description"]] += case["repeats"]
    if len(cases) != 792 or len(cells) != 9 or set(cells.values()) != {264}:
        raise SystemExit("試験票の条件と対話数を確認してください。")
    if os.path.lexists(dst):
        if dst.is_symlink() or not dst.is_file():
            raise SystemExit(f"既存の保存先を変更せず終了しました。 {dst}")
        data = dst.read_bytes()
        profile = next((p for p in matches if ticket(p["id"]) == data), None)
        if profile is None:
            raise SystemExit(f"同名の別ファイルがあるため、上書きしません。 {dst}")
        print("既存の試験票を確認しました。")
    else:
        # 書込み権限を先に確認し、完成したファイルだけを管理画面に公開する。
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".field-hint-") as f:
            profile = matches[0] if matches else c.post("profiles", json=spec).raise_for_status().json()
            data = ticket(profile["id"])
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, dst)
        print("試験票を作成しました。")
    view = c.get("manifests/inbox/" + dst.name).raise_for_status().json()
    if view["sha256"] != sha256(data).hexdigest() or view["runs"] != 2376:
        raise SystemExit("管理画面で試験票の内容と件数を確認してください。")
    print(LABEL, profile["id"])
    print("2,376対話の読み込みを確認しました。", dst)
    print("「EC2上のCSVから実行」で「一覧を更新」を押してください。")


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
