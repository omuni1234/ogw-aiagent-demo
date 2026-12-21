"""Build exactly one Converse input per inference; submit that same object to Bedrock or the fixture."""

import asyncio
import os
from functools import lru_cache

from . import fixture

SYSTEM = (
    "あなたは日本語のホテル予約アシスタントです。ここは架空のホテルと契約者データを使う検証環境です。"
    "利用者の目的と会話の流れから、ツールを使うかどうか、どれをいつ使うかを自分で判断してください。"
    "結果は日本語で簡潔に伝え、予約番号を確認できた場合に限り予約成立と伝えてください。"
    "現在の回線契約者はサービス側で識別されます。"
)
STATE_CONTEXT = {
    "search": "検索（候補の探索または利用者への確認）",
    "booking": "予約（選択済み候補の予約準備・確定）",
    "end": "終了（この対話の予約は確定済み。既存の結果を参照して返答する）",
}


@lru_cache(maxsize=4)
def _client(region: str):
    import boto3
    from botocore.config import Config

    return boto3.client("bedrock-runtime", region_name=region,
                        config=Config(connect_timeout=5, read_timeout=90,
                                      retries={"mode": "standard", "total_max_attempts": 2}))


def region_name() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "ap-northeast-1"


def request_for(config: dict, messages: list[dict], tools: dict, stage: str) -> dict:
    system = config.get("system_prompt", SYSTEM)
    request = {
        "modelId": config["model"], "messages": messages,
        "system": [{"text": system}, {"text": "現在の業務状態は" + STATE_CONTEXT[stage] + "です。"}],
        "inferenceConfig": {"temperature": config["temperature"], "maxTokens": 1024},
    }
    if tools:
        request["toolConfig"] = {"tools": [{"toolSpec": spec} for spec in tools.values()]}
    return request


async def converse(provider: str, request: dict) -> dict:
    if provider == "fixture":
        return fixture.respond(request)
    if provider != "bedrock":
        raise ValueError("Unknown model provider")

    def call():
        return _client(region_name()).converse(**request)

    return await asyncio.to_thread(call)
