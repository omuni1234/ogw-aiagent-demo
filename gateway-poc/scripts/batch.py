#!/usr/bin/env python3
"""Submit from an EC2 shell/SSM tunnel. A disconnected client never stops the job."""
import argparse
import sys
import time
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, nargs="?")
    parser.add_argument("--job", help="既存ジョブを監視・出力する")
    parser.add_argument("--out", type=Path, help="完了を待ち、結果CSVに保存する")
    parser.add_argument("--port", type=int, default=8100, help="ローカルの転送先ポート")
    args = parser.parse_args()
    if bool(args.csv) == bool(args.job):
        parser.error("入力CSVまたは --job の一方を指定してください")
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", timeout=60, trust_env=False) as client:
        job = args.job
        if args.csv:
            with args.csv.open("rb") as f:
                response = client.post("/api/jobs", files={"file": (args.csv.name, f, "text/csv")})
            if response.is_error:
                sys.exit(response.text)
            submitted = response.json()
            job = submitted["id"]
            print(f'ジョブ {job} / {submitted["total"]} 実行', flush=True)
        if args.out:
            while True:
                state = client.get(f"/api/jobs/{job}").raise_for_status().json()
                if state["status"] in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(1)
            with client.stream("GET", "/api/export/results.csv", params={"job_id": job}) as result:
                result.raise_for_status()
                with args.out.open("wb") as f:
                    for chunk in result.iter_bytes():
                        f.write(chunk)
            print(f'{state["completed"]} 完了 / {state["failed"]} 失敗 / {state["cancelled"]} 停止')
            return int(state["status"] != "completed")
        if args.job:
            print(client.get(f"/api/jobs/{job}").raise_for_status().json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
