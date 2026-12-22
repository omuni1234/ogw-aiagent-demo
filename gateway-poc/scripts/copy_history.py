"""停止した旧版のSQLite履歴を、新版の未使用の保存先へコピーする。"""
import argparse
import fcntl
import os
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory

DEFAULT = Path(__file__).resolve().parents[1] / "var" / "poc.sqlite3"


def check_destination(dest):
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = str(dest) + suffix
        if os.path.lexists(path):
            raise SystemExit(f"コピー中止。保存先に既存ファイルがあります。別の未使用パスを指定してください。\n{path}")


def copy_history(source, dest):
    source = source.expanduser().resolve()
    dest = dest.expanduser().absolute()
    if not source.is_file():
        raise SystemExit(f"旧DBが見つかりません。旧版で使用したPOC_DBを確認してください。\n{source}")
    check_destination(dest)
    with ExitStack() as stack:
        # v3の管理プロセスと同じロックを、旧側にファイルを作成せずに確認する。
        lock = Path(str(source) + ".admin.lock")
        if lock.exists():
            handle = stack.enter_context(lock.open("rb"))
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("旧版が稼働中です。検証完了後に旧サービスを停止してください。") from None
        db = stack.enter_context(closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)))
        db.execute("BEGIN")  # 状態の確認とbackupに同じスナップショットを使う
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"runs", "turns", "jobs", "events"} <= tables:
            raise SystemExit("旧版の履歴DBを確認できません。コピー元のパスを確認してください。")
        queued = db.execute("SELECT count(*) FROM runs WHERE status='queued'").fetchone()[0]
        running = db.execute("SELECT count(*) FROM runs WHERE status='running'").fetchone()[0]
        turns = db.execute("SELECT count(*) FROM turns WHERE status='running'").fetchone()[0]
        if queued or running or turns:
            raise SystemExit(f"コピー中止。待機中 {queued} 対話、実行中 {running} 対話・{turns} ターン。"
                             "旧版の再起動で待機中の試験が実行されます。docs/history.md を確認してください。")

        dest.parent.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(prefix=".history-", dir=dest.parent) as directory:
            staging = Path(directory) / "history.sqlite3"
            with closing(sqlite3.connect(staging)) as target:
                db.backup(target)
                # コピーを単一ファイルで公開し、新版の起動時にWALへ戻す。
                if target.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise SystemExit("コピーのジャーナルを確定できませんでした。")
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise SystemExit("コピーの整合性確認に失敗しました。")
            staging.chmod(0o600)
            check_destination(dest)
            os.link(staging, dest)  # 競合しても既存DBを置換しない
    print(f"履歴をコピーしました。新版の保存先は {dest}")
    if os.getenv("POC_DB"):
        print("環境変数POC_DBが設定されています。新版の起動前に上記の保存先に合わせてください。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="旧版の履歴DB")
    parser.add_argument("--dest", type=Path, default=DEFAULT,
                        help="未使用の保存先。既定は新版のvar/poc.sqlite3。POC_DBは参照しない")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        copy_history(args.source, args.dest)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise SystemExit(f"コピーできません。パス、読み書き権限、ディスク容量、DB形式を確認してください。\n{exc}") from None
