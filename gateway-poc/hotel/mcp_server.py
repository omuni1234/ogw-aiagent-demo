"""Hotel tool discovery and requests over real Streamable HTTP and HTTP JSON."""
import os

from httpx import AsyncClient
from mcp.types import Tool

from gateway.mcp_base import ToolGateway, install_health
from hotel.contracts import PATHS, TOKENS, TOOLS


class HotelGateway(ToolGateway):
    actor = "hotel_mcp"
    audit_layer = "hotel_mcp"

    def default_tools(self, cfg):
        return {name: Tool(name=name, description=t["description"], inputSchema=t["inputSchema"]["json"])
                for name, t in TOOLS.items()}

    def api_route(self, name, cfg):
        granted = frozenset(self.exposed(cfg))
        url = f"http://127.0.0.1:{int(os.getenv('POC_HOTEL_API_PORT','8104'))}{PATHS[name]}"
        return "POST", url, TOKENS[granted]

    def api_client(self):
        return AsyncClient(timeout=10, trust_env=False)


server = HotelGateway(name="Hotel", host="127.0.0.1", port=int(os.getenv("POC_HOTEL_MCP_PORT","8103")),
                      stateless_http=True, json_response=True, streamable_http_path="/mcp")
install_health(server)

if __name__ == "__main__":
    server.run(transport="streamable-http")
