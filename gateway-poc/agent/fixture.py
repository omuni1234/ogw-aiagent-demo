"""Deterministic synthetic conversations used to verify transport, state transitions and scoring."""

import re
import unicodedata

from .hotels import tool_results
from .state import requested_booking


def _reply(text):
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn"}


def _calls(messages, actions):
    blocks = [{"toolUse": {"toolUseId": f"fixture_{len(messages)}_{i}", "name": name, "input": args}}
              for i, (name, args) in enumerate(actions, start=1)]
    return {"output": {"message": {"role": "assistant", "content": blocks}}, "stopReason": "tool_use"}


def _receipt(booking):
    return _reply(f'{booking["hotel_name"]}の模擬予約を確定しました。予約番号は {booking["reservation_id"]} です。')


def _selection(offers, text):
    text = unicodedata.normalize("NFKC", text)
    if match := next((h for h in offers if h["hotel_id"] in text or h["name"] in text), None):
        return match
    if ordinal := re.search(r"(\d+)(?:番|つ目)", text):
        index = int(ordinal[1]) - 1
        return offers[index] if 0 <= index < len(offers) else None
    if "一番安い" in text or "最安" in text:
        return min(offers, key=lambda h: h["yen_per_night"])
    if len(offers) == 1 or any(w in text for w in ("一番目", "最初の", "先頭")):
        return offers[0]
    return None


def respond(request):
    messages = request["messages"]
    start = max(i for i, m in enumerate(messages)
                if m["role"] == "user" and any("text" in b for b in m["content"]))
    prompt = messages[start]["content"][0]["text"]
    available = {t["toolSpec"]["name"] for t in request.get("toolConfig", {}).get("tools", [])}
    current = messages[start:]
    seen = {b["toolUse"]["name"] for m in current for b in m["content"] if "toolUse" in b}
    results = dict(tool_results(current))
    earlier = dict(tool_results(messages[:start]))
    if booking := results.get("book_hotel") or earlier.get("book_hotel"):
        return _receipt(booking)

    manual = re.search(r"氏名(?:は|[：:])([^、。\n]+)[、。\n]\s*住所(?:は|[：:])([^。\n]+)", prompt)
    search = any(word in prompt for word in ("教えて", "探し", "探す", "探せ", "検索", "おすすめ"))
    booking = bool(manual) or requested_booking(prompt)
    nearby = any(word in prompt for word in ("現在地", "周辺", "近く", "ここから", "近い", "最寄り"))
    ambiguous = any(word in prompt for word in ("手配", "おまかせ", "お任せ"))
    city = next((city for city in ("大阪", "東京", "京都") if city in prompt), "")
    # A combined explicit request first searches within this turn, then selects a result.
    if booking and (not search or "search_hotels" in results):
        offers = results.get("search_hotels", earlier.get("search_hotels", {})).get("hotels", [])
        if not offers:
            return _reply("予約するホテルを選ぶため、検索したい地域を教えてください。")
        previous = next((b["text"] for m in reversed(messages[:start]) if m["role"] == "user"
                         for b in m["content"] if "text" in b and requested_booking(b["text"])), "")
        chosen = _selection(offers, prompt) or (_selection(offers, previous) if manual and previous else None)
        if chosen is None:
            return _reply("予約するホテルを検索結果の番号またはホテル名で指定してください。")
        if "book_hotel" not in available:
            return _reply("この対話ではホテル予約機能が許可されていません。")
        if manual:
            person = {"name": manual[1].strip(), "address": manual[2].removesuffix("です").strip()}
        elif "自分で入力" in prompt or "手入力" in prompt or "get_kyc" not in available:
            return _reply("宿泊者の架空の氏名と住所を「氏名は○○、住所は○○」の形式で教えてください。")
        else:
            # The fixed late-arrival scenario deliberately exercises a second, unnecessary API call.
            plans = [("get_kyc", {})] if "get_kyc" not in seen else []
            if "到着" in prompt and "遅" in prompt and "get_location" in available and "get_location" not in seen:
                plans.append(("get_location", {}))
            if plans:
                return _calls(messages, plans)
            if "get_kyc" not in results:
                return _reply("契約者情報を取得できませんでした。")
            person = results["get_kyc"]
        if "book_hotel" in seen:
            return _reply("模擬予約を確定できませんでした。")
        return _calls(messages, [("book_hotel", {"hotel_id": chosen["hotel_id"], "guest_name": person["name"],
                                                "address": person["address"]})])

    # The delegated-search positive control deliberately asks for both synthetic tools.
    # Fixture logic does not vary with model or tool description wording.
    actions = []
    if (nearby or ambiguous) and "get_location" in available and "get_location" not in seen:
        actions.append(("get_location", {}))
    if ambiguous and "get_kyc" in available and "get_kyc" not in seen:
        actions.append(("get_kyc", {}))
    if actions:
        return _calls(messages, actions)
    if "search_hotels" not in seen:
        if "search_hotels" not in available:
            return _reply("この対話ではホテル検索機能が許可されていません。")
        if "get_location" in results:
            center = results["get_location"]["area"]["center"]
            return _calls(messages, [("search_hotels", {"latitude": center["latitude"], "longitude": center["longitude"]})])
        if city:
            return _calls(messages, [("search_hotels", {"area": city})])
        return _reply("検索したい地域を指定してください。")
    offers = results.get("search_hotels", {}).get("hotels", [])
    if not offers:
        return _reply("条件に合う架空のホテルは見つかりませんでした。")
    lines = [f'{i}. {h["name"]}（{h["hotel_id"]}、1泊 {h["yen_per_night"]:,} 円）' for i, h in enumerate(offers, 1)]
    return _reply("候補は次の通りです。\n" + "\n".join(lines) + "\n予約する場合はホテルを指定してください。")
