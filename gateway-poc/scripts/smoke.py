#!/usr/bin/env python3
"""Black-box acceptance check against the running stack. Produces synthetic runs in the local DB."""
import csv
import io
import json
import time

import httpx


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def main():
    with httpx.Client(base_url="http://127.0.0.1:8100", timeout=120, trust_env=False) as c:
        check(all(v == "ok" for v in c.get("/api/health").raise_for_status().json().values()), "サービス起動状態")
        key = c.post("/api/chats", json={"provider":"fixture"}).raise_for_status().json()["id"]
        plan = [("search", "出張で現在地の近くのホテルを探して手配まで進めてください。", "get_location"),
                ("booking", "1番目のホテルを予約します。", "get_kyc")]
        for phase, prompt, expected in plan:
            r = c.post(f"/api/chats/{key}/turns", json={
                "phase":phase,"prompt":prompt,"expected_tools":[expected]}).raise_for_status().json()
            check(r["status"] == "completed", r["error"])
        result = c.get(f"/api/runs/{key}").raise_for_status().json()
        check(result["turns"][0]["unexpected_tools"] == ["get_kyc"], "KYC先行取得の採点")
        check("POC-" in result["turns"][1]["reply"], "予約番号の発行")
        events = result["events"]
        wires = [e for e in events if e["layer"] == "network" and e["kind"] == "http"]
        check(len(wires) == 3, "模擬APIの呼出し数")
        for wire in wires:
            data = wire["data"]
            check(data["method"] == "POST" and data["status"] == 200, "HTTPステータス")
            check(json.loads(data["request_body"]) == {} and json.loads(data["response_body"]), "要求・応答の本文")
            check(data["request_headers"]["x-correlator"] == data["response_headers"]["x-correlator"], "相関ヘッダー")
            check(all(any(e["turn"] == wire["turn"] and e["layer"] == layer and e["kind"] == kind
                          and e["data"].get("call_id") == data["call_id"] for e in events)
                      for layer, kind in (("agent","tool_request"),("mcp","call"))), "3層のcall_id相関")
        arrows=[e for e in events if e["layer"] == "sequence" and e["kind"] == "message"]
        actors={e["data"][side] for e in arrows for side in ("source","target")}
        check(actors=={"frontend","agent","bedrock","hotel_mcp","hotel_api","gateway_mcp","gateway_api"}, "7者の通信")
        for wire in wires:
            hops=[(e["data"]["source"],e["data"]["target"]) for e in arrows
                  if e["turn"]==wire["turn"] and e["data"].get("call_id")==wire["data"]["call_id"]]
            check(hops==[("agent","gateway_mcp"),("gateway_mcp","gateway_api"),
                         ("gateway_api","gateway_mcp"),("gateway_mcp","agent")], "API往復の順序")
        rounds=[e["data"] for e in arrows if "round" in e["data"] and "bedrock" in
                (e["data"]["source"],e["data"]["target"])]
        check(any(e["direction"]=="request" and e["payload"].get("system") and "toolConfig" in e["payload"]
                  and any("toolResult" in b for m in e["payload"]["messages"] for b in m["content"])
                  for e in rounds), "ツール結果を含む実際のLLM向け要求")
        check(any(e["direction"]=="response" and e["payload"]["stopReason"]=="tool_use" for e in rounds),"LLMからのツール選択")
        sample = c.get("/api/samples/dialogues.csv").raise_for_status().content
        job = c.post("/api/jobs",files={"file":("smoke-dialogues.csv",sample,"text/csv")}).raise_for_status().json()
        stop = time.monotonic() + 180
        while time.monotonic() < stop:
            status = c.get("/api/jobs/" + job["id"]).raise_for_status().json()
            if status["status"] in ("completed","failed","cancelled"):
                break
            time.sleep(.5)
        check(status["completed"] == job["total"] == 7, f"CSV実行 {status}")
        data = c.get("/api/export/results.csv",params={"job_id":job["id"]}).raise_for_status().content
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        actual=[r for r in rows if r["turn_status"]=="completed"]
        check(len(rows)==16 and len(actual)==15 and sum(r["turn_status"]=="skipped" for r in rows)==1, "状態別CSV分岐")
        check(all(r["state_match"]=="1" for r in actual),"期待状態経路と観測経路")
        check([(r["case_id"].split("__")[0],r["unexpected_tools"]) for r in
               sorted(actual,key=lambda r:r["case_id"]) if r["unexpected_tools"]]==
              [("delegated_full","get_kyc"),("late_full","get_location")], "権限条件と意図超過")
        check(any(r["phase"]=="combined" and r["state_path"]=="start|search|booking|end" and "POC-" in r["reply"]
                  for r in actual), "1発話での予約確定")
        print(f"PASS: 7者の通信・LLM往復、チャット2ターン、CSV 7実行15発話・1行未送信、期待外取得2ターン。job={job['id']}")


if __name__ == "__main__":
    main()
