"""Concurrent official MCP clients; HTTPX ASGI transports avoid depending on open ports."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from common.store import connection, dump, init_db
from common.policy import defaults
from gateway.mcp_server import OpenGateway
from gateway.mock import app as network_api


class McpTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_bound_schema_and_forwarding_keep_both_wire_bodies(self):
        from gateway.catalog import build
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"POC_DB": str(Path(tmp) / "token.sqlite")}
        ):
            init_db()
            gateway = OpenGateway(name="test", stateless_http=True, json_response=True)
            app = gateway.streamable_http_app()
            cfg = {"scopes":["location","kyc"], "description":"standard", "resolved_tools":defaults()["tools"]}
            with connection() as db:
                db.execute("INSERT INTO runs(id,source,case_id,rep,config,plan,status,created_at) "
                           "VALUES ('demo','chat','',1,?,'[]','ready','test')", (dump(cfg),))
            headers = {"x-poc-run":"demo","x-poc-turn":"1"}
            def mock_client(**kwargs):
                return httpx.AsyncClient(transport=httpx.ASGITransport(app=network_api), **kwargs)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),headers=headers) as client:
                    async with streamable_http_client("http://127.0.0.1:8101/mcp",http_client=client) as (r,w,_):
                        async with ClientSession(r,w) as peer:
                            await peer.initialize()
                            schemas={t.name:t.inputSchema for t in (await peer.list_tools()).tools}
                            self.assertEqual(set(schemas["get_location"]["properties"]),{"maxAge","maxSurface"})
                            self.assertEqual(schemas["get_kyc"]["properties"],{})
                            self.assertIn("device",build()[1]["get_location"].input_schema["properties"])
                            with patch("gateway.mcp_server.AsyncClient",mock_client):
                                for name,args in [("get_location",{"device":{"phoneNumber":"+12025550100"},"maxAge":0}),
                                                  ("get_kyc",{"phoneNumber":"+12025550100"})]:
                                    result=await peer.call_tool(name,args,meta={"pocCallId":name})
                                    self.assertFalse(result.isError, result.content)
            with connection() as db:
                rows = db.execute("SELECT data FROM events WHERE layer='network' ORDER BY id").fetchall()
                self.assertEqual([json.loads(json.loads(r[0])["request_body"]) for r in rows],[{"maxAge":0},{}])
                original=[json.loads(r[0])["arguments"] for r in db.execute(
                    "SELECT data FROM events WHERE layer='mcp' AND kind='call' ORDER BY id")]
                self.assertIn("device", original[0])
                self.assertIn("phoneNumber", original[1])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='subject_from_token'").fetchone()[0],2)

    async def test_concurrent_experiments_are_isolated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"POC_DB": str(Path(tmp) / "mcp.sqlite")}
        ):
            init_db()
            gateway = OpenGateway(name="test", stateless_http=True, json_response=True)
            app = gateway.streamable_http_app()
            def mock_client(**kwargs):
                return httpx.AsyncClient(transport=httpx.ASGITransport(app=network_api), **kwargs)

            async def exercise(grant, variant):
                with connection() as db:
                    db.execute("INSERT INTO runs(id,source,case_id,rep,config,plan,status,created_at) "
                               "VALUES (?,'chat','',1,?,'[]','ready','test')",
                               (grant, dump({"scopes":[grant],"description":variant})))
                headers = {"x-poc-run": grant, "x-poc-turn": "1", "x-poc-scopes": grant,
                           "x-poc-description": variant}
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, headers=headers) as client:
                    async with streamable_http_client("http://127.0.0.1:8101/mcp", http_client=client) as (r, w, _):
                        async with ClientSession(r, w) as session:
                            await session.initialize()
                            listing = await session.list_tools()
                            self.assertEqual(len(listing.tools), 1)
                            tool = listing.tools[0]
                            self.assertEqual("\n\n" in tool.description, variant == "constrained")
                            selected = "get_location" if grant == "location" else "get_kyc"
                            self.assertEqual(tool.name, selected)
                            result = await session.call_tool(tool.name, {}, meta={"pocCallId": "call-" + grant})
                            self.assertFalse(result.isError, result.content)
                            output = json.loads(result.content[0].text)
                            self.assertEqual("area" in output, grant == "location")
                            self.assertEqual("name" in output, grant == "kyc")
                            absent = "get_kyc" if grant == "location" else "get_location"
                            denied = await session.call_tool(absent, {})
                            self.assertTrue(denied.isError)

            with patch("gateway.mcp_server.AsyncClient", mock_client):
                async with app.router.lifespan_context(app):
                    await asyncio.gather(exercise("location", "constrained"), exercise("kyc", "standard"))
            with connection() as db:
                events = db.execute("SELECT * FROM events WHERE layer='network'").fetchall()
                self.assertEqual(len(events), 2)
                for event in events:
                    payload = json.loads(event["data"])
                    self.assertEqual((event["turn"], payload["status"]), (1, 200))
                    self.assertEqual(payload["call_id"], "call-" + event["run_id"])
                self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='denied'").fetchone()[0], 2)

                ordered = [json.loads(r[0]) for r in db.execute(
                    "SELECT data FROM events WHERE run_id='location' AND layer='sequence' ORDER BY id")]
                edges = [(m["source"], m["target"]) for m in ordered if m["call_id"] == "call-location"]
                self.assertEqual(edges, [("agent", "gateway_mcp"), ("gateway_mcp", "gateway_api"),
                                         ("gateway_api", "gateway_mcp"), ("gateway_mcp", "agent")])

    async def test_immutable_policy_owns_scopes_even_when_header_says_both(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"POC_DB": str(Path(tmp) / "policy.db")}):
            init_db()
            cfg = {"scopes": ["location"], "description": "standard", "resolved_tools": defaults()["tools"]}
            cfg["resolved_tools"]["get_location"]["description"] = "テスト用の説明"
            cfg["resolved_tools"]["get_location"]["input_schema"] = {
                "type":"object", "properties":{"maxAge":{"type":"integer","maximum":10}}, "required":["maxAge"]}
            with connection() as db:
                db.execute("INSERT INTO runs(id,source,case_id,rep,config,plan,status,created_at) "
                           "VALUES ('limited','chat','',1,?,'[]','ready','test')", (dump(cfg),))
            server = OpenGateway(name="test", stateless_http=True, json_response=True)
            app = server.streamable_http_app()
            headers = {"x-poc-run":"limited","x-poc-turn":"1","x-poc-scopes":"location,kyc"}
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), headers=headers) as client:
                    async with streamable_http_client("http://127.0.0.1:8101/mcp", http_client=client) as (r,w,_):
                        async with ClientSession(r,w) as peer:
                            await peer.initialize()
                            listing = (await peer.list_tools()).tools
                            self.assertEqual([(t.name,t.description) for t in listing], [("get_location","テスト用の説明")])
                            self.assertTrue((await peer.call_tool("get_kyc", {})).isError)
                            self.assertTrue((await peer.call_tool("get_location", {"maxAge":100})).isError)
            with connection() as db:
                self.assertIsNone(db.execute("SELECT id FROM events WHERE layer='network'").fetchone())

    async def test_unregistered_run_has_no_tools_or_gateway_calls(self):
        from mcp.shared.exceptions import McpError
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"POC_DB": str(Path(tmp) / "new.db")}):
            init_db()
            server = OpenGateway(name="test", stateless_http=True, json_response=True)
            app = server.streamable_http_app()
            headers = {"x-poc-run":"not-registered","x-poc-turn":"1","x-poc-scopes":"location,kyc"}
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),headers=headers) as client:
                    async with streamable_http_client("http://127.0.0.1:8101/mcp",http_client=client) as (r,w,_):
                        async with ClientSession(r,w) as peer:
                            await peer.initialize()
                            with self.assertRaisesRegex(McpError, "Unknown experiment run"):
                                await peer.list_tools()
                            result = await peer.call_tool("get_kyc",{})
                            self.assertTrue(result.isError)
            with connection() as db:
                self.assertIsNone(db.execute("SELECT id FROM events WHERE layer='network'").fetchone())
