"""Local hotel tools, HTTP routes and synthetic bearer grants."""
from agent.hotels import TOOLS

PATHS = {"search_hotels": "/hotel/v1/search", "book_hotel": "/hotel/v1/book"}
TOKENS = {
    frozenset(): "hotel-demo-no-grant",
    frozenset({"search_hotels"}): "hotel-demo-search",
    frozenset({"book_hotel"}): "hotel-demo-book",
    frozenset(PATHS): "hotel-demo-search-and-book",
}
GRANTS = {"Bearer " + token: names for names, token in TOKENS.items()}
