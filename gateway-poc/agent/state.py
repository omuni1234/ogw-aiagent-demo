"""Observable business-state transitions, separate from the model/tool execution loop."""

import re
import unicodedata

from .hotels import tool_results


def recovered_stage(history):
    """Old conversations might have persisted messages but no state events."""
    if not history:
        return "start"
    if any(name == "book_hotel" and value.get("reservation_id") for name, value in tool_results(history)):
        return "end"
    return "search"


def requested_booking(prompt):
    normalized = unicodedata.normalize("NFKC", prompt)
    if re.search(r"予約(?:は|を)?(?:しない|不要|しません|まだ|せず)|まだ予約|予約しなく|キャンセル", normalized):
        return False
    return bool(re.search(r"予約(?:を)?(?:します|して|する|お願い|をお願い|したい|に進)|確定(?:して|します|する)", normalized))


def selected_booking(prompt, hotels):
    """An explicit selection in this scenario starts preparation before guest details exist.

    The hotel API's validated booking result remains the authoritative completion signal.
    This check labels a state; it neither selects a tool nor grants permission.
    """
    if not hotels or not requested_booking(prompt):
        return False
    text = unicodedata.normalize("NFKC", prompt)
    if any(h["hotel_id"] in text or h["name"] in text for h in hotels):
        return True
    if match := re.search(r"(\d+)(?:番|つ目)", text):
        return 1 <= int(match[1]) <= len(hotels)
    return bool(re.search("一番安い|最安|先頭|最初の|一番目", text)) or len(hotels) == 1


def latest_offers(history):
    return next((v.get("hotels", []) for name, v in reversed(tool_results(history)) if name == "search_hotels"), [])
