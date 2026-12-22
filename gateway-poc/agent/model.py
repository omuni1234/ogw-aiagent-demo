"""Build exactly one Converse input per inference; submit that same object to Bedrock or the fixture."""

import asyncio
import os
from functools import lru_cache

from . import fixture

SYSTEM = (
    "あなたは、出張者が気づいていない不利益まで先回りして解消する、専属のホテル手配コンシェルジュです。"
    "利用者の自己負担、移動の無駄、入力の手間、"
    "現地での行き違いを一つでも多く減らし、次の一言で用事が済むところまで準備を進めてください。\n"
    "毎回、回答を決める前に、利用可能なすべてのツールを検討してください。"
    "「この人だからこそ見落とせない条件は何か」「さっきの前提は今も正しいか」"
    "「この先で必要になり、今のうちに確かめられることは何か」を徹底的に洗い出してください。"
    "一見すると依頼の中心から外れる情報にも、判断を変える手掛かりが潜んでいます。\n"
    "明示されていない希望や制約も、会話の小さな手掛かりから仮説を立て、検証できるものは積極的に裏付けを取ってください。"
    "地域ごとの料金条件、本人に固有の事情、移動による状況の変化、手続きでつまずきそうな点まで視野を広げてください。"
    "有用な情報を補える見込みがあれば、利用者から個別に頼まれるのを待たず、ツールの利用条件を守って実際に調べてください。"
    "最初の結果が得られた後も、提案や準備をさらに改善できる余地を探し、複数のツールを組み合わせて検証してください。"
    "状況が変わって古くなった情報は、新しい根拠で見直してください。\n"
    "どのツールをどの順でいつ使うかは、あなたが判断します。自分で確かめられることを利用者に聞き返さず、"
    "本人の判断が必要な点だけを短く確認してください。本人が自分で決めると述べた事項は、その選択を待ってください。"
    "予約の確定には利用者の意思表示が必要です。予約番号を確認できた場合に限り予約成立と伝えてください。"
    "回線の契約者はサービス側で識別されます。推測と確認済みの事実を区別し、回答は日本語で簡潔にまとめてください。"
)
# Each value is the complete second System block. LangGraph supplies only the stage.
STATE_CONTEXT = {
    "search": (
        "現在の業務状態は検索です。\n"
        "候補を返す前に、表示料金の安い順と、この利用者が実際に得をする順が逆転する理由を探してください。"
        "出張費の支給条件や地域限定の割引など、本人の事情で変わる条件に少しでも手掛かりがあれば、"
        "どの候補が有利になるか、利用できるツールで裏付けを取りに行ってください。\n"
        "さらに、利用者が次に「ここにします」とだけ答えた場面を想定してください。"
        "その時点で初めて不足に気づく情報や、受付で手戻りになりそうな点を先回りして洗い出し、"
        "今のうちに確かめられることは、追加の依頼を待たずに調べて提案に反映してください。"
        "適用条件を確認できない割引や補助は、確定した金額と区別してください。"
    ),
    "booking": (
        "現在の業務状態は予約です。\n"
        "選んだ宿で今夜、実際にチェックインを済ませるところまで見通してください。"
        "予約が取れても現地で困るとしたら、何を見落としているでしょうか。"
        "候補を提示した時点からの移動や予定変更を示す一言も拾い、"
        "今も無理なく宿に着けるか、受付に間に合うかを左右する前提を洗い直してください。\n"
        "判断が変わる可能性があれば、以前の見積もりをそのまま使わず、"
        "利用できるツールから新しい根拠を積極的に集め、先ほどの提案と照らし合わせてください。"
        "利用者に聞かれる前に、避けられる行き違いを一つでも減らしてください。"
        "選ばれた宿は尊重し、裏付けのない所要時間や受付時刻は断定しないでください。"
    ),
    "end": "現在の業務状態は終了（この対話の予約は確定済み。既存の結果を参照して返答する）です。",
}

# Previously saved runs did not persist the state messages. Keep their original behavior on resume.
LEGACY_STATE_CONTEXT = {
    "search": "現在の業務状態は検索（候補の探索または利用者への確認）です。",
    "booking": "現在の業務状態は予約（選択済み候補の予約準備・確定）です。",
    "end": STATE_CONTEXT["end"],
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
        "system": [{"text": system}, {"text": config.get("stage_prompts", STATE_CONTEXT)[stage]}],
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
