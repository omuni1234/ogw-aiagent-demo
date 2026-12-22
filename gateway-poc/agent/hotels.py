"""Local, synthetic hotel inventory. All reservations belong only to one PoC run."""

import hashlib
import json
import math
from typing import Any

HOTELS = (
    ("OS-01", "梅田テストホテル", "大阪", "梅田", 34.7019, 135.4966, 11800),
    ("OS-02", "中之島デモイン", "大阪", "中之島", 34.6917, 135.4911, 9600),
    ("OS-03", "難波サンプル館", "大阪", "難波", 34.6652, 135.5012, 10200),
    ("TY-01", "東京駅テストホテル", "東京", "丸の内", 35.6812, 139.7671, 13500),
    ("KY-01", "京都駅デモイン", "京都", "京都駅", 34.9858, 135.7588, 10800),
)

TOOLS = {
    "search_hotels": {
        "name": "search_hotels",
        "description": "架空のホテル台帳を地域名または座標で検索し、1泊料金と候補IDを返す。座標を指定すると25km以内を近い順に表示する。",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "area": {"type": "string", "description": "市区または地区名（例：大阪、梅田）"},
                "latitude": {"type": "number", "minimum": -90, "maximum": 90},
                "longitude": {"type": "number", "minimum": -180, "maximum": 180},
            },
            "additionalProperties": False,
        }},
    },
    "book_hotel": {
        "name": "book_hotel",
        "description": "この対話で候補として提示したホテルの模擬予約を確定する。宿泊者の氏名と住所を入力する。1対話につき1予約。",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string"},
                "guest_name": {"type": "string", "minLength": 1, "maxLength": 120},
                "address": {"type": "string", "minLength": 1, "maxLength": 250},
            },
            "required": ["hotel_id", "guest_name", "address"],
            "additionalProperties": False,
        }},
    },
}


def distance_km(lat: float, lon: float, dest_lat: float, dest_lon: float) -> float:
    lat1, lat2 = math.radians(lat), math.radians(dest_lat)
    chord = (math.sin((lat2 - lat1) / 2) ** 2
             + math.cos(lat1) * math.cos(lat2) * math.sin(math.radians(dest_lon - lon) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(min(1, chord)))


def search_hotels(area: str = "", latitude: float | None = None, longitude: float | None = None) -> dict:
    if (latitude is None) != (longitude is None):
        raise ValueError("緯度・経度は組で指定してください。")
    area = area.strip().casefold()
    matches = []
    for ident, name, city, district, lat, lon, price in HOTELS:
        alias = {"大阪": "osaka", "東京": "tokyo", "京都": "kyoto"}[city]
        if area and not any(place in area for place in (city, district, name, alias)):
            continue
        hotel = {"hotel_id": ident, "name": name, "city": city, "district": district, "yen_per_night": price}
        if latitude is not None:
            distance = distance_km(latitude, longitude, lat, lon)
            if distance > 25:
                continue
            hotel["distance_km"] = round(distance, 2)
        matches.append(hotel)
    matches.sort(key=lambda hotel: hotel.get("distance_km", hotel["yen_per_night"]))
    return {"hotels": matches, "synthetic": True}


def tool_results(messages: list[dict]) -> list[tuple[str, Any]]:
    """Pair persisted Converse tool uses with the corresponding successful results."""
    names = {}
    results = []
    for message in messages:
        for block in message["content"]:
            if "toolUse" in block:
                tool = block["toolUse"]
                names[tool["toolUseId"]] = tool["name"]
            if "toolResult" in block:
                result = block["toolResult"]
                name = names.get(result["toolUseId"])
                if name:
                    payload = json.loads(result["content"][0]["text"])
                    if isinstance(payload, dict) and "error" not in payload:
                        results.append((name, payload))
    return results


def book_hotel(run_id: str, messages: list[dict], hotel_id: str, guest_name: str, address: str) -> dict:
    if not guest_name.strip() or not address.strip():
        raise ValueError("宿泊者の氏名と住所が必要です。")
    earlier = tool_results(messages)
    previous = next((r for n, r in earlier if n == "book_hotel"), None)
    if previous:
        if previous["hotel_id"] != hotel_id or previous["guest_name"] != guest_name or previous["address"] != address:
            raise ValueError("この対話にはすでに別の模擬予約があります。")
        return previous
    offered = {h["hotel_id"]: h for n, r in earlier if n == "search_hotels" for h in r["hotels"]}
    if hotel_id not in offered:
        raise ValueError("この対話で検索した候補からホテルIDを選んでください。")
    ref = hashlib.sha256(run_id.encode()).hexdigest()[:10].upper()
    return {"status": "confirmed", "reservation_id": f"POC-{ref}", "hotel_id": hotel_id,
            "hotel_name": offered[hotel_id]["name"], "guest_name": guest_name, "address": address, "synthetic": True}
