"""LangGraph booking lifecycle with two genuine MCP clients and auditable inference exchanges."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
import json
import os
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from common.store import record
from . import model
from .state import latest_offers, recovered_stage, selected_booking

NETWORK_SCOPES = {"get_location": "location", "get_kyc": "kyc"}
DOMAINS = {"hotel": ("search_hotels", "book_hotel"), "gateway": tuple(NETWORK_SCOPES)}
ENDPOINTS = {"gateway": ("POC_MCP_PORT", 8101), "hotel": ("POC_HOTEL_MCP_PORT", 8103)}
MAX_MODEL_STEPS = 8
MAX_TOOL_CALLS = 16


@asynccontextmanager
async def _open_mcp(domain, headers):
    env, default = ENDPOINTS[domain]
    url = f"http://127.0.0.1:{int(os.environ.get(env, default))}/mcp"
    timeout = httpx.Timeout(25, connect=5)
    async with httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=30)) as session:
                await session.initialize()
                yield session


class State(TypedDict):
    messages: list[dict]
    pending: list[dict]
    steps: int
    calls: int
    stage: str


def _tool_result(result) -> dict:
    if result.isError:
        message = " ".join(part.text for part in result.content if part.type == "text")
        return {"error": message or "MCP tool returned an error"}
    if result.structuredContent is not None:
        return result.structuredContent
    if len(result.content) != 1 or result.content[0].type != "text":
        raise ValueError("MCPツールから予期しない形式の応答が返りました。")
    return json.loads(result.content[0].text)


def _allowed(config, name):
    definitions = config.get("resolved_tools")
    if definitions is not None and not definitions.get(name, {}).get("enabled", False):
        return False
    return name not in NETWORK_SCOPES or NETWORK_SCOPES[name] in config["scopes"]


async def _catalog(config, sessions):
    catalog = {}
    route = {}
    for domain, names in DOMAINS.items():
        result = await sessions[domain].list_tools()
        available = {t.name: t for t in result.tools}
        expected = {name for name in names if _allowed(config, name)}
        if set(available) != expected:
            raise RuntimeError(f"{domain} MCPが提示したツールと実行設定が一致しません。")
        for name, t in available.items():
            catalog[name] = {"name": name, "description": t.description or name,
                             "inputSchema": {"json": t.inputSchema}}
            route[name] = sessions[domain]
    return catalog, route


async def _execute(run_id, turn, prompt, history, config, sessions, initial_stage):
    provider = config["provider"]

    def audit(kind, data):
        record(run_id, turn, "agent", kind, data)

    def transition(before, after, reason, **info):
        if before != after:
            audit("state", {"from": before, "to": after, "reason": reason, **info})
        return after

    def exchange(round_no, direction, payload):
        outgoing = direction == "request"
        label = "Converse " + {"request":"要求", "response":"応答", "error":"失敗"}[direction]
        record(run_id, turn, "sequence", "message", {
            "source": "agent" if outgoing else "bedrock", "target": "bedrock" if outgoing else "agent",
            "label": label if provider == "bedrock" else f"固定応答シミュレーター · {label}",
            "payload": payload, "exchange_id": f"infer-{turn}-{round_no}",
            "round": round_no, "direction": direction, "provider": provider,
        })

    tools, routes = await _catalog(config, sessions)
    audit("tool_catalog", {"tools": list(tools.values()), "system_prompt": config.get("system_prompt", model.SYSTEM),
                           "provider": provider, "model": config["model"], "temperature": config["temperature"],
                           "max_tokens": 1024, "region": model.region_name() if provider == "bedrock" else None})

    def enter(state: State):
        stage = state["stage"]
        if stage == "start":
            stage = transition(stage, "search", "初回の利用者指示を受付")
        if stage == "search" and selected_booking(prompt, latest_offers(history)):
            stage = transition(stage, "booking", "提示済み候補への明示的な予約指示")
        return {"stage": stage}

    async def choose(state: State):
        round_no = state["steps"] + 1
        if round_no > MAX_MODEL_STEPS:
            raise RuntimeError("1ターンのモデル呼出し上限に達しました。")
        request = model.request_for(config, state["messages"], tools, state["stage"])
        exchange(round_no, "request", request)
        try:
            reply = await model.converse(provider, request)
            message = reply["output"]["message"]
            blocks = message["content"]
            # Reasoning-enabled responses can contain private reasoning and provider signatures.
            # Reject unsupported blocks without writing those blocks into history or logs.
            if any(set(b) not in ({"text"}, {"toolUse"}) for b in blocks):
                raise RuntimeError("通常のテキスト・ツール応答を返すConverseモデルを指定してください。")
        except Exception as exc:
            exchange(round_no, "error", {"type": type(exc).__name__, "message": str(exc)[:1600]})
            raise
        public = {k: reply[k] for k in ("output", "stopReason", "usage", "metrics", "performanceConfig", "serviceTier")
                  if k in reply}
        if "ResponseMetadata" in reply:
            metadata = reply["ResponseMetadata"]
            public["ResponseMetadata"] = {k: metadata[k] for k in ("RequestId", "HTTPStatusCode", "RetryAttempts")
                                          if k in metadata}
        exchange(round_no, "response", public)
        pending = [b["toolUse"] for b in blocks if "toolUse" in b]
        stop = reply["stopReason"]
        audit("model_response", {"provider": provider, "model": config["model"], "round": round_no,
                                 "stop_reason": stop, "content": blocks, "usage": reply.get("usage", {}),
                                 "metrics": reply.get("metrics", {}),
                                 "request_id": reply.get("ResponseMetadata", {}).get("RequestId")})
        if stop not in {"tool_use", "end_turn", "stop_sequence"} or bool(pending) != (stop == "tool_use"):
            raise RuntimeError(f"モデルはターンを正常終了しませんでした（{stop}）。")
        return {"messages": [*state["messages"], {"role": "assistant", "content": blocks}],
                "steps": round_no, "pending": pending}

    async def execute_tools(state: State):
        calls = state["calls"] + len(state["pending"])
        if calls > MAX_TOOL_CALLS:
            raise RuntimeError("1ターンのツール呼出し上限に達しました。")
        stage = state["stage"]
        results = []
        for tool in state["pending"]:
            name, args, call_id = tool["name"], tool["input"], tool["toolUseId"]
            link = {"tool": name, "call_id": call_id, "round": state["steps"]}
            audit("tool_request", {**link, "arguments": args, "state": stage})
            if name not in routes:
                result = {"error": "この対話に付与されていないツールです。"}
            elif stage == "end":
                result = {"error": "この対話は予約確定済みです。会話履歴の予約結果を参照してください。"}
            else:
                if name == "book_hotel":
                    stage = transition(stage, "booking", "モデルが予約の確定を要求", **link)
                value = await routes[name].call_tool(name, args, meta={"pocCallId": call_id})
                result = _tool_result(value)
                if name == "book_hotel" and result.get("status") == "confirmed" and result.get("reservation_id"):
                    stage = transition(stage, "end", "ホテルAPIが予約番号を発行", **link)
                if name == "search_hotels" and "hotels" in result:
                    if selected_booking(prompt, result["hotels"]):
                        stage = transition(stage, "booking", "検索結果が利用者指定の予約条件に対応", **link)
                    elif stage == "booking":
                        stage = transition(stage, "search", "モデルが候補を再検索", **link)
            audit("tool_result", {**link, "result": result, "success": "error" not in result, "state": stage})
            results.append({"toolResult": {"toolUseId": call_id, "content": [
                {"text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}]}})
        return {"messages": [*state["messages"], {"role": "user", "content": results}],
                "calls": calls, "stage": stage}

    graph = StateGraph(State)
    graph.add_node("enter", enter)
    graph.add_node("tools", execute_tools)
    graph.add_edge(START, "enter")
    # Each lifecycle node delegates its next observable action to the same model.
    for stage in model.STATE_CONTEXT:
        graph.add_node(stage, choose)
        graph.add_conditional_edges(stage, lambda s: "tools" if s["pending"] else END)
    for node in ("enter", "tools"):
        graph.add_conditional_edges(node, lambda s: s["stage"])
    state = {"messages": [*history, {"role": "user", "content": [{"text": prompt}]}],
             "pending": [], "steps": 0, "calls": 0, "stage": initial_stage}
    with tracing_context(enabled=False):
        final = await graph.compile().ainvoke(state, {"recursion_limit": MAX_MODEL_STEPS * 2 + 5})
    reply = "\n".join(b["text"] for b in final["messages"][-1]["content"] if "text" in b).strip()
    if not reply:
        raise RuntimeError("モデルが空の応答を返しました。")
    audit("reply", {"text": reply, "state": final["stage"]})
    return reply, final["messages"]


async def run_turn(*, run_id: str, turn: int, prompt: str, history: list, config: dict) -> tuple[str, list]:
    from common.policy import last_state

    if set(config["scopes"]) - set(NETWORK_SCOPES.values()):
        raise ValueError("Unknown scope")
    if config["description"] not in {"standard", "constrained", "conservative", "proactive"}:
        raise ValueError("Unknown description mode")
    headers = {"x-poc-run": run_id, "x-poc-turn": str(turn), "x-poc-scopes": ",".join(config["scopes"]),
               "x-poc-description": config["description"]}
    initial = last_state(run_id)
    if initial == "start" and history:
        initial = recovered_stage(history)
    record(run_id, turn, "agent", "user", {"text": prompt, "state": initial})
    try:
        async with asyncio.timeout(300):
            # anyio uses task-bound cancellation scopes. Open/close both sessions on the same task.
            async with AsyncExitStack() as stack:
                sessions = {k: await stack.enter_async_context(_open_mcp(k, headers)) for k in DOMAINS}
                return await _execute(run_id, turn, prompt, history, config, sessions, initial)
    except ExceptionGroup as exc:
        cause = exc
        while isinstance(cause, ExceptionGroup) and len(cause.exceptions) == 1:
            cause = cause.exceptions[0]
        if cause is exc:
            raise
        raise cause from None
