import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from jsonschema import Draft4Validator, FormatChecker

from common.store import connection, init_db
from gateway.catalog import Documents, build
from gateway.fixture import PROFILE, TOKENS
from gateway.mock import app


class CatalogTests(unittest.TestCase):
    def test_tool_definitions_follow_spec(self):
        doc, ops = build()
        self.assertEqual(set(doc["paths"]), {
            "/location-retrieval/v0.5/retrieve", "/kyc-fill-in/v0.4/fill-in",
        })
        for op in ops.values():
            original = doc["paths"][op.path]["post"]
            self.assertEqual(op.text("standard"), original.get("description") or original["summary"])
            self.assertTrue(op.text("constrained").startswith(op.text("standard") + "\n"))
            self.assertNotIn('"$ref"', json.dumps(op.input_schema))

    def test_catalog_integrates_external_path_and_request_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "parts").mkdir()
            (root / "catalog.yaml").write_text(
                "operations: [{source: api.yaml, operationId: lookup, tool: get_sample, "
                "grant: sample, constraint: sample}]"
            )
            (root / "api.yaml").write_text(
                "servers: [{url: '{apiRoot}/sample/v1'}]\n"
                "components: {schemas: {}, securitySchemes: {}}\n"
                "paths: {/lookup: {$ref: 'parts/method.yaml'}}"
            )
            (root / "parts" / "method.yaml").write_text(
                "post:\n  operationId: lookup\n  description: read sample\n"
                "  requestBody: {content: {application/json: {schema: {$ref: 'body.yaml'}}}}\n"
                "  responses: {'200': {description: OK}}"
            )
            (root / "parts" / "body.yaml").write_text("type: object\nproperties: {limit: {type: integer}}")
            spec, operations = build(root)
            self.assertIn("/sample/v1/lookup", spec["paths"])
            self.assertEqual(operations["get_sample"].input_schema["properties"]["limit"]["type"], "integer")
            self.assertEqual(operations["get_sample"].text("standard"), "read sample")

    def test_external_refs_relative_to_defining_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "schemas").mkdir()
            (root / "schemas" / "common.yaml").write_text("objects:\n  key/value: {type: integer}\n")
            a = root / "schemas" / "body.yaml"
            a.write_text("schema: {$ref: 'common.yaml#/objects/key~1value'}")
            doc = {"$ref": "schemas/body.yaml#/schema"}
            self.assertEqual(Documents(root).expand(doc, root / "entry.yaml"), {"type": "integer"})
            a.write_text("schema: {$ref: '#/schema'}")
            with self.assertRaisesRegex(ValueError, "Recursive"):
                Documents(root).expand(doc, root / "entry.yaml")
            with self.assertRaisesRegex(ValueError, "outside"):
                Documents(root).expand({"$ref": "../private.yaml"}, root / "entry.yaml")


class MockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        p = patch.dict("os.environ", {"POC_DB": str(Path(self.directory.name) / "trace.db")})
        p.start()
        self.addCleanup(p.stop)
        init_db()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock")
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {"x-poc-run": "gateway-test", "x-poc-turn": "1", "x-correlator": "corr-42",
                        "content-type": "application/json"}
        self.doc, self.ops = build()

    async def request(self, tool, grants=(), body=b"{}", **extra):
        token = TOKENS[frozenset(grants)]
        headers = {**self.headers, "Authorization": "Bearer " + token, **extra}
        result = await self.client.post(self.ops[tool].path, headers=headers, content=body)
        with connection() as db:
            trace = json.loads(db.execute("SELECT data FROM events WHERE layer='network' AND kind='http' ORDER BY id DESC LIMIT 1").fetchone()[0])
        self.assertEqual(trace["status"], result.status_code)
        self.assertEqual(trace["request_body"], body.decode())
        self.assertEqual(trace["response_body"], result.text)
        self.assertEqual(trace["request_headers"]["authorization"], "[redacted]")
        self.assertEqual(trace["response_headers"]["x-correlator"], "corr-42")
        schema = self.ops[tool].responses[str(result.status_code)]["content"]["application/json"]["schema"]
        Draft4Validator(schema, format_checker=FormatChecker()).validate(result.json())
        return result

    async def test_location_area_schema_and_wire(self):
        result = await self.request("get_location", ["location"], b'{ "maxAge": 0 }')
        self.assertEqual(result.status_code, 200)
        area = result.json()["area"]
        self.assertEqual(area["areaType"], "CIRCLE")
        Draft4Validator(self.doc["components"]["schemas"]["get_location.Circle"]).validate(area)
        self.assertGreater(area["radius"], 0)

    async def test_kyc_scoped_fields(self):
        result = await self.request("get_kyc", ["kyc"])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), PROFILE)

    async def test_scope_check_does_not_trust_header(self):
        result = await self.request("get_kyc", ["location"], **{"x-poc-scopes": "kyc"})
        self.assertEqual((result.status_code, result.json()["code"]), (403, "PERMISSION_DENIED"))

    async def test_invalid_bearer(self):
        result = await self.request("get_kyc", Authorization="Bearer unissued")
        self.assertEqual((result.status_code, result.json()["code"]), (401, "UNAUTHENTICATED"))

    async def test_duplicate_identity_and_impossible_precision(self):
        for tool, grant, body, code in (
            ("get_kyc", "kyc", b'{"phoneNumber":"+12025550100"}', "UNNECESSARY_IDENTIFIER"),
            ("get_location", "location", b'{"device":{"phoneNumber":"+12025550100"}}', "UNNECESSARY_IDENTIFIER"),
            ("get_location", "location", b'{"maxSurface":1}', "LOCATION_RETRIEVAL.UNABLE_TO_FULFILL_MAX_SURFACE"),
        ):
            with self.subTest(tool=tool):
                result = await self.request(tool, [grant], body)
                self.assertEqual((result.status_code, result.json()["code"]), (422, code))

    async def test_wire_preserves_unread_body_duplicate_headers_and_non_utf8(self):
        headers = list(self.headers.items()) + [("x-demo", "first"), ("x-demo", "second")]
        result = await self.client.request("PUT", self.ops["get_kyc"].path, headers=headers, content=b"\xff")
        self.assertEqual(result.status_code, 405)
        with connection() as db:
            trace = json.loads(db.execute("SELECT data FROM events WHERE layer='network' AND kind='http'").fetchone()[0])
        self.assertEqual(trace["request_body_encoding"], "base64")
        self.assertEqual(trace["request_body"], "/w==")
        self.assertEqual([v for k, v in trace["request_header_pairs"] if k == "x-demo"], ["first", "second"])
        self.assertEqual(trace["response_body"], result.text)

    async def test_bad_json_and_schema(self):
        for body in (b"", b"[", b"null", b'{"maxSurface":"small"}'):
            with self.subTest(body=body):
                result = await self.request("get_location", ["location"], body)
                self.assertEqual((result.status_code, result.json()["code"]), (400, "INVALID_ARGUMENT"))
