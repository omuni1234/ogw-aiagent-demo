"""Start the single-instance stack, verify readiness and stop sibling services together."""
import http.client
import os
import signal
import socket
import subprocess
import sys
import time

from common.store import ROOT, init_db


def main():
    os.umask(0o077)
    os.chdir(ROOT)
    init_db()
    os.environ.update({"LANGCHAIN_TRACING_V2": "false", "LANGSMITH_TRACING": "false",
                       "PYTHONDONTWRITEBYTECODE": "1", "AWS_EC2_METADATA_V1_DISABLED": "true"})
    services = [("gateway.mock", int(os.getenv("POC_MOCK_PORT", "8102")), "/health"),
                ("gateway.mcp_server", int(os.getenv("POC_MCP_PORT", "8101")), "/health"),
                ("hotel.api", int(os.getenv("POC_HOTEL_API_PORT", "8104")), "/health"),
                ("hotel.mcp_server", int(os.getenv("POC_HOTEL_MCP_PORT", "8103")), "/health"),
                ("app.server", 8100, "/api/settings")]
    if len({port for _, port, _ in services}) != len(services):
        raise RuntimeError("内部サービスのポートが重複しています")
    for _, port, _ in services:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"127.0.0.1:{port} は使用中です")
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    children = []
    try:
        for module, port, path in services:
            proc = subprocess.Popen([sys.executable, "-m", module])
            children.append(proc)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and not stopped:
                if proc.poll() is not None:
                    raise RuntimeError(f"{module} の起動に失敗しました（exit {proc.returncode}）")
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                    try:
                        conn.request("GET", path)
                        if conn.getresponse().status == 200:
                            break
                    finally:
                        conn.close()
                except OSError:
                    pass
                time.sleep(0.15)
            else:
                if stopped:
                    return
                raise RuntimeError(f"{module} の起動がタイムアウトしました")
        print("管理画面 http://127.0.0.1:8100/ — 終了は Ctrl+C", flush=True)
        while not stopped:
            for (name, _, _), proc in zip(services, children):
                if proc.poll() is not None:
                    raise RuntimeError(f"{name} が終了しました（exit {proc.returncode}）")
            time.sleep(0.3)
    finally:
        for proc in reversed(children):
            if proc.poll() is None:
                proc.terminate()
        for proc in reversed(children):
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    main()
