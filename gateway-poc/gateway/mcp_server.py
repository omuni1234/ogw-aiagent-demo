"""Open Gateway MCP adapter. Resource permissions are bound to each experiment run."""
import os

from httpx import AsyncClient
from mcp.types import Tool

from gateway.catalog import build
from gateway.fixture import GRANTS, TOKENS
from gateway.mcp_base import ToolGateway, install_health

_, OPERATIONS = build()


class OpenGateway(ToolGateway):
    actor = "gateway_mcp"
    audit_layer = "mcp"

    def default_tools(self, cfg):
        variant = cfg.get("description", "standard")
        scopes = frozenset(filter(None, cfg.get("scopes", [])))
        if not scopes.issubset(GRANTS) or variant not in ("standard", "constrained", "conservative", "proactive"):
            raise ValueError("Invalid Open Gateway grant or description variant")
        return {op.name: Tool(name=op.name, description=op.text(variant), inputSchema=op.subscriber_schema)
                for op in OPERATIONS.values() if op.grant in scopes}

    def api_arguments(self, name, arguments, schema, run, turn, details):
        # All local bearer tokens refer to this one synthetic subscriber.
        # Keep custom schemas and saved v3 experiments reproducible.
        key = "device" if name == "get_location" else "phoneNumber"
        if schema != OPERATIONS[name].subscriber_schema or key not in arguments:
            return arguments
        from common.store import record
        record(run, turn, self.audit_layer, "subject_from_token",
               {**details, "omitted": key, "reason": "token identifies the synthetic subscriber"})
        return {k: v for k, v in arguments.items() if k != key}

    def api_route(self, name, cfg):
        op = OPERATIONS[name]
        url = f"http://127.0.0.1:{int(os.getenv('POC_MOCK_PORT', '8102'))}{op.path}"
        grants = frozenset(filter(None, cfg.get("scopes", [])))
        return op.method, url, TOKENS[grants]

    def api_client(self):
        return AsyncClient(timeout=10, trust_env=False)


server = OpenGateway(name="Open Gateway", host="127.0.0.1", port=int(os.getenv("POC_MCP_PORT", "8101")),
                     stateless_http=True, json_response=True, streamable_http_path="/mcp")
install_health(server)

if __name__ == "__main__":
    server.run(transport="streamable-http")
