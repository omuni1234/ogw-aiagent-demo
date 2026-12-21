"""Run-scoped MCP catalog and loopback HTTP forwarding for the two tool servers."""
import re
from uuid import uuid4

from httpx import HTTPError
from jsonschema import Draft202012Validator
from referencing import Registry
from mcp.server.fastmcp import FastMCP
from mcp.types import TextContent, Tool
from starlette.responses import JSONResponse

from common.store import record
from gateway.wire import WireTrace


class ToolGateway(FastMCP):
    actor = ""
    audit_layer = ""

    def streamable_http_app(self):
        app = super().streamable_http_app()
        app.add_middleware(WireTrace, source="agent", target=self.actor, paths={"/mcp": ""})
        return app

    def experiment(self):
        from common.policy import run_policy
        ctx = self.get_context().request_context
        headers = ctx.request.headers
        run = headers.get("x-poc-run", "")
        raw_turn = headers.get("x-poc-turn", "")
        if not run or len(run) > 128 or not re.fullmatch(r"[0-9]{1,9}", raw_turn):
            raise ValueError("Missing or invalid experiment run/turn headers")
        cfg = run_policy(run)
        if cfg is None:
            raise ValueError("Unknown experiment run. Create a run before using MCP tools.")
        return run, int(raw_turn), cfg

    def exposed(self, cfg):
        defaults = self.default_tools(cfg)
        if "resolved_tools" not in cfg:
            return defaults
        result = {}
        for name, item in defaults.items():
            spec = cfg["resolved_tools"].get(name, {})
            if spec.get("enabled"):
                result[name] = Tool(name=name, description=spec["description"], inputSchema=spec["input_schema"])
        return result

    async def list_tools(self):
        run, turn, cfg = self.experiment()
        exposed = list(self.exposed(cfg).values())
        record(run, turn, self.audit_layer, "tools_list", {
            "description_mode": cfg.get("description", "standard"), "grants": cfg.get("scopes", []),
            "tools": [{"name": t.name, "description": t.description} for t in exposed],
        })
        return exposed

    def api_arguments(self, name, arguments, schema, run, turn, details):
        return arguments

    async def call_tool(self, name, arguments):
        run, turn, cfg = self.experiment()
        incoming = getattr(self.get_context().request_context.meta, "pocCallId", None)
        call = incoming if isinstance(incoming, str) and re.fullmatch(r"[A-Za-z0-9_:.\-]{1,128}",incoming) else str(uuid4())
        correlator = str(uuid4())
        details = {"tool": name, "call_id": call, "x_correlator": correlator}
        record(run, turn, self.audit_layer, "call", {**details, "arguments": arguments,
                                                    "description_mode": cfg.get("description","standard")})
        tools = self.exposed(cfg)
        if name not in tools:
            record(run, turn, self.audit_layer, "denied", details)
            raise ValueError("Permission denied. Tool is unavailable with the current grant.")
        schema = tools[name].inputSchema
        if "resolved_tools" in cfg and schema != self.default_tools(cfg)[name].inputSchema:
            validator = Draft202012Validator(schema, registry=Registry(), format_checker=Draft202012Validator.FORMAT_CHECKER)
            error = next(validator.iter_errors(arguments), None)
            if error:
                record(run, turn, self.audit_layer, "validation_error", {**details, "error": error.message})
                raise ValueError(f"Tool input rejected by the experiment schema: {error.message}")
        body = self.api_arguments(name, arguments, schema, run, turn, details)
        method, url, token = self.api_route(name, cfg)
        headers = {"authorization": "Bearer " + token, "x-correlator": correlator, "x-poc-run": run,
                   "x-poc-turn": str(turn), "x-poc-call": call}
        try:
            async with self.api_client() as client:
                response = await client.request(method, url, headers=headers, json=body)
        except HTTPError as exc:
            record(run, turn, self.audit_layer, "transport_error", {**details, "error": str(exc)})
            raise RuntimeError("Mock API transport failed") from exc
        record(run, turn, self.audit_layer, "result", {**details,"status":response.status_code})
        if response.is_error:
            raise ValueError(f"Mock API HTTP {response.status_code}: {response.text}")
        return [TextContent(type="text", text=response.text)]


def install_health(server):
    @server.custom_route("/health", methods=["GET"])
    async def health(request):
        return JSONResponse({"service": server.actor, "status": "ok"})
