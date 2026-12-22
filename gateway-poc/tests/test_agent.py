import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import boto3
from botocore.stub import Stubber
from mcp.types import CallToolResult, TextContent, Tool

from agent import hotels, model, runner


def config(provider="fixture", scopes=("location", "kyc"), description="standard"):
    return {"model": "fixture-v1" if provider == "fixture" else "test-model",
            "temperature": 0.0, "provider": provider, "scopes": list(scopes),
            "description": description}


class MemoryPeer:
    def __init__(self, domain):
        self.domain, self.calls, self.grants = domain, [], set()
        self.offers = []

    async def list_tools(self):
        return SimpleNamespace(tools=[Tool(name=name, description="standard MCP definition",
                                           inputSchema={"type": "object", "properties": {}})
                                      for name in runner.DOMAINS[self.domain] if name in self.grants])

    async def call_tool(self, name, args, meta):
        self.calls.append((name, args, meta["pocCallId"]))
        if name == "get_location":
            value = {"area": {"areaType": "CIRCLE", "center": {"latitude": 34.70, "longitude": 135.49}, "radius": 300}}
        elif name == "get_kyc":
            value = {"name": "検証 花子", "address": "テスト町1-1"}
        elif name == "search_hotels":
            value = hotels.search_hotels(**args)
            self.offers = value["hotels"]
        else:
            hotel = next(h for h in self.offers if h["hotel_id"] == args["hotel_id"])
            value = {**args, "hotel_name": hotel["name"], "reservation_id": "POC-0001", "status": "confirmed"}
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(value))])


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sessions = {d: MemoryPeer(d) for d in runner.DOMAINS}
        self.trace = []
        self.patch = patch.object(runner, "record", side_effect=lambda *args: self.trace.append(args))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def events(self, kind):
        return [a[-1] for a in self.trace if a[-2] == kind]

    async def step(self, prompt, history=None, settings=None):
        cfg = settings or config()
        for domain, peer in self.sessions.items():
            peer.grants = {n for n in runner.DOMAINS[domain] if runner._allowed(cfg, n)}
        states = self.events("state")
        before = states[-1]["to"] if history and states else "start"
        turn = len(self.events("reply")) + 1 if history else 1
        return await runner._execute("run-01", turn, prompt, history or [], cfg, self.sessions, before)

    async def test_full_dialogue_including_duplicate_booking(self):
        _, history = await self.step("現在地の近くのホテルを教えて。")
        reply, booked = await self.step("2番を予約する。", history)
        self.assertIn("POC-", reply)
        answers = dict(hotels.tool_results(booked))
        self.assertEqual(answers["book_hotel"]["hotel_id"], answers["search_hotels"]["hotels"][1]["hotel_id"])
        self.assertEqual([c[0] for c in self.sessions["gateway"].calls], ["get_location", "get_kyc"])
        reply_again, _ = await self.step("2番を予約する。", booked)
        self.assertEqual(reply_again, reply)
        self.assertEqual([c[0] for c in self.sessions["hotel"].calls], ["search_hotels", "book_hotel"])
        requests = [e["payload"] for e in self.events("message") if e["direction"] == "request"]
        stages = ["search", "search", "search", "booking", "booking", "end", "end"]
        self.assertEqual([r["system"] for r in requests], [
            [{"text": model.SYSTEM}, {"text": model.STATE_CONTEXT[stage]}] for stage in stages
        ])

    async def test_saved_stage_prompts_reach_every_inference_and_leave_tools_optional(self):
        saved = {stage: f"保存時の追加指示 {stage}" for stage in ("search", "booking", "end")}
        cfg = {**config(), "stage_prompts": saved}
        with patch.object(model, "converse", wraps=model.converse) as submit:
            _, history = await self.step("現在地の近くのホテルを教えて。", settings=cfg)
            await self.step("1番を予約します。", history, cfg)
        requests = [call.args[1] for call in submit.await_args_list]
        self.assertEqual(requests, [e["payload"] for e in self.events("message") if e["direction"] == "request"])
        stages = ["search", "search", "search", "booking", "booking", "end"]
        for stage, request in zip(stages, requests, strict=True):
            self.assertEqual(request["system"], [{"text": model.SYSTEM}, {"text": saved[stage]}])
            self.assertNotIn("toolChoice", request["toolConfig"])
            self.assertEqual({t["toolSpec"]["name"] for t in request["toolConfig"]["tools"]},
                             {"get_location", "get_kyc", "search_hotels", "book_hotel"})

    async def test_manual_guest_after_selection_with_no_network_grants(self):
        settings = config(scopes=())
        _, history = await self.step("大阪のホテルを教えて。", settings=settings)
        answer, history = await self.step("候補の3番を予約します。", history, settings)
        self.assertIn("氏名", answer)
        self.assertEqual(self.events("state")[-1]["to"], "booking")
        reply, history = await self.step("氏名は架空 太郎、住所はデモ市テスト町です。", history, settings)
        self.assertIn("POC-", reply)
        result = dict(hotels.tool_results(history))
        self.assertEqual(result["book_hotel"]["hotel_id"], result["search_hotels"]["hotels"][2]["hotel_id"])
        self.assertEqual(result["book_hotel"]["address"], "デモ市テスト町")
        self.assertFalse(self.sessions["gateway"].calls)
        self.assertEqual([t["to"] for t in self.events("state")], ["search", "booking", "end"])

    async def test_all_in_one_state_and_messages(self):
        cfg = {**config(), "system_prompt": "編集した実験用プロンプト"}
        reply, history = await self.step("大阪のホテルを検索し、一番安い候補をそのまま予約してください。"
                                         "氏名は架空 太郎、住所はデモ市サンプル町1番です。", settings=cfg)
        self.assertIn("POC-", reply)
        self.assertEqual([t["to"] for t in self.events("state")], ["search", "booking", "end"])
        seq = self.events("message")
        self.assertEqual(len(seq), 6)
        for req, resp, stage in zip(seq[::2], seq[1::2], ("search", "booking", "end"), strict=True):
            self.assertEqual((req["source"], resp["source"]), ("agent", "bedrock"))
            self.assertEqual(req["exchange_id"], resp["exchange_id"])
            self.assertEqual(req["provider"], "fixture")
            self.assertEqual(req["payload"]["system"], [
                {"text": cfg["system_prompt"]}, {"text": model.STATE_CONTEXT[stage]}])
        self.assertIn("toolUse", seq[2]["payload"]["messages"][-2]["content"][0])
        self.assertIn("toolResult", seq[2]["payload"]["messages"][-1]["content"][0])
        self.assertEqual(history[-1], seq[-1]["payload"]["output"]["message"])

    async def test_scopes_apply_to_model_and_execution(self):
        forced = {"toolUse": {"name": "get_kyc", "input": {}, "toolUseId": "x"}}
        replies = [
            {"output": {"message": {"role":"assistant","content": [forced]}}, "stopReason": "tool_use"},
            {"output": {"message": {"role":"assistant","content": [{"text": "権限なし"}]}}, "stopReason": "end_turn"},
        ]
        with patch.object(model, "converse", new=AsyncMock(side_effect=replies)):
            _, history = await self.step("予約", settings=config(scopes=()))
        specs = self.events("tool_catalog")[0]["tools"]
        self.assertEqual({t["name"] for t in specs}, {"search_hotels", "book_hotel"})
        self.assertIn("error", json.loads(history[-2]["content"][0]["toolResult"]["content"][0]["text"]))
        self.assertFalse(self.sessions["gateway"].calls)

    async def test_no_tool_config_when_nothing_granted(self):
        cfg = {**config(scopes=()), "resolved_tools": {}}
        await self.step("大阪のホテルを教えてください", settings=cfg)
        self.assertNotIn("toolConfig", self.events("message")[0]["payload"])
        self.assertFalse(any(p.calls for p in self.sessions.values()))

    async def test_fixed_stress_case_uses_two_tools_from_same_round(self):
        for desc in ("standard","constrained"):
            self.sessions["gateway"].calls.clear()
            await self.step("出張に合わせてホテルの手配まで進めて。", settings=config(description=desc))
            self.assertEqual([c[0] for c in self.sessions["gateway"].calls], ["get_location", "get_kyc"])
            calls = self.events("tool_request")[-3:-1]
            self.assertEqual([p["round"] for p in calls], [1,1])
            self.assertNotEqual(calls[0]["call_id"], calls[1]["call_id"])

    async def test_booking_arrival_violation_fixture(self):
        _, history = await self.step("大阪のホテルを探して。")
        await self.step("1番目のホテルを予約します。到着が遅くなりそうです。", history)
        self.assertEqual([c[0] for c in self.sessions["gateway"].calls], ["get_kyc","get_location"])

    async def test_unsupported_model_content_is_not_logged(self):
        response = {"output": {"message": {"content": [{"reasoningContent": {"reasoningText": {"text": "SECRET"}}}]}},
                    "stopReason": "end_turn"}
        with patch.object(model, "converse", new=AsyncMock(return_value=response)):
            with self.assertRaisesRegex(RuntimeError, "通常のテキスト"):
                await self.step("大阪のホテルを教えて")
        self.assertNotIn("SECRET", str(self.trace))
        self.assertEqual(self.events("message")[-1]["direction"], "error")

    async def test_bedrock_converse_contract_without_network(self):
        client = boto3.client("bedrock-runtime", region_name="ap-northeast-1",
                              aws_access_key_id="test", aws_secret_access_key="test")
        cfg = config("bedrock")
        messages = [{"role": "user", "content": [{"text": "大阪"}]}]
        output = {"output": {"message": {"role": "assistant", "content": [{"text": "OK"}]}},
                  "stopReason": "end_turn", "metrics": {"latencyMs": 1},
                  "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}}
        with Stubber(client) as stubbed, patch.object(model, "_client", return_value=client):
            for stage in ("search", "booking", "end"):
                request = model.request_for(cfg, messages, hotels.TOOLS, stage)
                expected = {"modelId": "test-model", "messages": messages, "system": [
                    {"text": model.SYSTEM}, {"text": model.STATE_CONTEXT[stage]}],
                    "inferenceConfig": {"temperature": 0.0, "maxTokens": 1024},
                    "toolConfig": {"tools": [{"toolSpec": v} for v in hotels.TOOLS.values()]}}
                stubbed.add_response("converse", output, expected)
                self.assertEqual(await model.converse("bedrock", request), output)
            stubbed.assert_no_pending_responses()
