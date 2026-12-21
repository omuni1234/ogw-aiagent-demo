"""Hotel wire behavior: real MCP SDK and isolated hotel inventory with HTTPX ASGI transports."""
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from common.policy import defaults
from common.store import connection, dump, init_db
from hotel.api import app as api, init_ledger
from hotel.contracts import PATHS, TOKENS
from hotel.mcp_server import HotelGateway


class HotelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict("os.environ", {"POC_DB": str(Path(tmp.name) / "hotel.db")})
        env.start()
        self.addCleanup(env.stop)
        init_db()
        init_ledger()

    def install(self, key, tools=None, history=None):
        cfg = {"description": "standard", "scopes": [], "resolved_tools": tools or defaults()["tools"]}
        with connection() as db:
            db.execute("""INSERT INTO runs(id,source,case_id,rep,config,plan,history,status,created_at)
                        VALUES (?,'chat','',1,?,'[]',?,'ready','test')""", (key, dump(cfg), dump(history or [])))

    @asynccontextmanager
    async def client(self, run):
        server = HotelGateway(name="test", stateless_http=True, json_response=True)
        app = server.streamable_http_app()
        api_transport = httpx.ASGITransport(app=api)
        client_factory = lambda **opts: httpx.AsyncClient(transport=api_transport, **opts)
        with patch("hotel.mcp_server.AsyncClient", client_factory):
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             headers={"x-poc-run": run, "x-poc-turn": "1"}) as transport:
                    async with streamable_http_client("http://127.0.0.1:8103/mcp", http_client=transport) as (r,w,_):
                        async with ClientSession(r,w) as peer:
                            await peer.initialize()
                            yield peer

    async def test_mcp_and_api_order_payload_ids_and_wire(self):
        self.install("nested")
        async with self.client("nested") as peer:
            self.assertEqual({x.name for x in (await peer.list_tools()).tools}, set(PATHS))
            result = await peer.call_tool("search_hotels", {"area":"大阪"}, meta={"pocCallId":"pick"})
            self.assertFalse(result.isError)
            picked = json.loads(result.content[0].text)["hotels"][0]["hotel_id"]
            args = {"hotel_id":picked, "guest_name":"検証 花子", "address":"架空市"}
            reservation = await peer.call_tool("book_hotel", args, meta={"pocCallId":"reserve"})
            self.assertFalse(reservation.isError)
            again = await peer.call_tool("book_hotel", args, meta={"pocCallId":"retry"})
            self.assertEqual(reservation.content[0].text, again.content[0].text)
            conflict = await peer.call_tool("book_hotel", {**args,"guest_name":"別人"}, meta={"pocCallId":"other"})
            self.assertTrue(conflict.isError)
        with connection() as db:
            entries = [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM events WHERE layer='sequence' AND kind='message' ORDER BY id")]
        self.assertTrue(any(x["rpc_method"] == "initialize" and x["source"] == "agent" for x in entries))
        self.assertTrue(any(x["rpc_method"] == "tools/list" and x["target"] == "agent" for x in entries))
        matched = [x for x in entries if x["call_id"] == "reserve"]
        self.assertEqual([(x["source"],x["target"]) for x in matched],
                         [("agent","hotel_mcp"),("hotel_mcp","hotel_api"),
                          ("hotel_api","hotel_mcp"),("hotel_mcp","agent")])
        mcp_in, http_in, http_out, mcp_out = matched
        self.assertEqual(mcp_in["exchange_id"], mcp_out["exchange_id"])
        self.assertEqual(http_in["exchange_id"], http_out["exchange_id"])
        self.assertEqual(json.loads(mcp_in["payload"]["body"])["params"]["arguments"], args)
        self.assertEqual(json.loads(http_in["payload"]["body"]),args)
        self.assertEqual(dict(http_in["payload"]["headers"])["authorization"],"[redacted]")
        self.assertEqual(json.loads(http_out["payload"]["body"])["status"],"confirmed")

    async def test_profile_affects_actual_catalog_and_authorization(self):
        tools = defaults()["tools"]
        tools["search_hotels"].update(description="地区の指定が必須です", input_schema={
            "type":"object", "properties":{"area":{"type":"string"}}, "required":["area"]})
        tools["book_hotel"]["enabled"] = False
        self.install("filtered",tools)
        async with self.client("filtered") as peer:
            listing = (await peer.list_tools()).tools
            self.assertEqual([(t.name,t.description,t.inputSchema) for t in listing],
                             [("search_hotels",tools["search_hotels"]["description"],tools["search_hotels"]["input_schema"])])
            self.assertTrue((await peer.call_tool("book_hotel", {})).isError)
            self.assertTrue((await peer.call_tool("search_hotels", {})).isError)
        with connection() as db:
            hits = db.execute("SELECT 1 FROM events WHERE layer='sequence' AND json_extract(data,'$.target')='hotel_api'")
            self.assertEqual(hits.fetchall(),[])

    async def test_api_run_isolation_and_scope(self):
        self.install("A")
        self.install("B")
        args = {"hotel_id":"OS-01","guest_name":"検証 花子","address":"架空市"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url="http://hotel") as c:
            def headers(run, granted):
                return {"x-poc-run":run,"x-poc-turn":"1","authorization":"Bearer "+TOKENS[frozenset(granted)]}
            denied = await c.post(PATHS["book_hotel"],json=args, headers=headers("A",["search_hotels"]))
            self.assertEqual(denied.status_code,403)
            search = await c.post(PATHS["search_hotels"],json={"area":"大阪"},headers=headers("A",PATHS))
            self.assertEqual(search.status_code,200)
            unoffered = await c.post(PATHS["book_hotel"],json=args,headers=headers("B",PATHS))
            self.assertEqual(unoffered.status_code,409)
            booked = await c.post(PATHS["book_hotel"],json=args,headers=headers("A",PATHS))
            self.assertTrue(booked.json()["reservation_id"].startswith("POC-"))

    async def test_resume_candidates_from_pre_mcp_history(self):
        cached = [{"hotel_id":"OS-02", "name":"中之島デモイン"}]
        history = [{"role":"assistant","content":[{"toolUse":{"name":"search_hotels","toolUseId":"prior"}}]},
                   {"role":"user","content":[{"toolResult":{"toolUseId":"prior","content":[
                       {"text":dump({"hotels":cached})}]}}]}]
        self.install("upgraded",history=history)
        async with self.client("upgraded") as peer:
            args = {"hotel_id":"OS-02","guest_name":"検証 花子","address":"架空市"}
            result = await peer.call_tool("book_hotel", args)
            self.assertFalse(result.isError)
            self.assertEqual(json.loads(result.content[0].text)["hotel_name"], cached[0]["name"])
