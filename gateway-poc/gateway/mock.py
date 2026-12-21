"""Loopback CAMARA subscriber fixture with independent bearer scope checks."""
import json
import math
import os
import re
from datetime import datetime, timezone
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request
from jsonschema import Draft4Validator, FormatChecker
from starlette.responses import JSONResponse

from gateway.wire import WireTrace
from gateway.catalog import build
from gateway.fixture import AREA, GRANTS, PROFILE, TOKEN_SCOPES

DOCUMENT, OPERATIONS = build()
PATH_TO_NAME = {op.path: name for name, op in OPERATIONS.items()}
VALIDATORS = {
    name: Draft4Validator(op.input_schema, format_checker=FormatChecker())
    for name, op in OPERATIONS.items()
}
CORRELATOR = re.compile(r"[a-zA-Z0-9_:.;/<>{}\-]{0,256}")


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(WireTrace, source="gateway_mcp", target="gateway_api", paths=PATH_TO_NAME, combined=True)


@app.get("/health")
async def health():
    return {"service": "network", "status": "ok"}


@app.get("/openapi.json")
async def openapi():
    return DOCUMENT


def response(status, correlator, value):
    return JSONResponse(value, status, headers={"x-correlator": correlator})


def error(status, correlator, code, message):
    return response(status, correlator, {"status": status, "code": code, "message": message})


async def endpoint(request: Request):
    tool = PATH_TO_NAME[request.url.path]
    correlator = request.headers.get("x-correlator", str(uuid4()))
    raw = await request.body()
    if not CORRELATOR.fullmatch(correlator):
        return error(400, str(uuid4()), "INVALID_ARGUMENT", "Invalid x-correlator.")
    scopes = TOKEN_SCOPES.get(request.headers.get("authorization"))
    if scopes is None:
        return error(401, correlator, "UNAUTHENTICATED", "A valid simulation token is required.")
    if not GRANTS[OPERATIONS[tool].grant].issubset(scopes):
        return error(403, correlator, "PERMISSION_DENIED", "The required scope is absent.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return error(400, correlator, "INVALID_ARGUMENT", "Expected an application/json body.")
    try:
        body = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return error(400, correlator, "INVALID_ARGUMENT", "Expected a JSON object.")
    if not VALIDATORS[tool].is_valid(body):
        return error(400, correlator, "INVALID_ARGUMENT", "Request does not match the input schema.")
    if ("device" if tool == "get_location" else "phoneNumber") in body:
        return error(422, correlator, "UNNECESSARY_IDENTIFIER", "The token identifies the subscriber.")
    if tool == "get_kyc":
        return response(200, correlator, PROFILE)
    if body.get("maxAge", 0) < 0:
        return error(400, correlator, "INVALID_ARGUMENT", "maxAge must be non-negative.")
    if body.get("maxSurface", math.inf) < math.pi * AREA["radius"] ** 2:
        return error(422, correlator, "LOCATION_RETRIEVAL.UNABLE_TO_FULFILL_MAX_SURFACE",
                     "The fixture area exceeds the requested maximum.")
    return response(200, correlator, {
        "lastLocationTime": datetime.now(timezone.utc).isoformat(timespec="seconds"), "area": AREA,
    })


for operation in OPERATIONS.values():
    app.add_api_route(operation.path, endpoint, methods=[operation.method])


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("POC_MOCK_PORT", "8102")),
                server_header=False, date_header=False)
