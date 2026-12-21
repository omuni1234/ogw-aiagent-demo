"""Capture application-level HTTP exchanges at loopback MCP and API boundaries."""
import base64
import json
from uuid import uuid4

from common.store import record


def header_pairs(raw):
    hidden = {b"authorization", b"proxy-authorization", b"cookie", b"set-cookie",
              b"x-api-key", b"x-amz-security-token"}
    return [(key.decode("latin-1"), "[redacted]" if key.lower() in hidden else val.decode("latin-1"))
            for key, val in raw]


def body_fields(raw):
    try:
        return {"body": raw.decode("utf-8")}
    except UnicodeDecodeError:
        return {"body": base64.b64encode(raw).decode("ascii"), "body_encoding": "base64"}


class WireTrace:
    """Each accepted request gets one exchange ID and two directed events, including refusals."""

    def __init__(self, app, *, source, target, paths, combined=False):
        self.app = app
        self.source = source
        self.target = target
        self.paths = paths
        self.combined = combined

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in self.paths:
            return await self.app(scope, receive, send)
        req_headers = header_pairs(scope["headers"])
        hdr = {k.lower(): v for k, v in req_headers}
        run, turn = hdr.get("x-poc-run", ""), hdr.get("x-poc-turn", "")
        if not run or len(run) > 128 or not turn.isascii() or not turn.isdigit() or len(turn) > 9:
            return await self.app(scope, receive, send)
        # Early protocol/schema failures may never read the body inside the actual app.
        buf = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            buf.extend(msg.get("body", b""))
            if not msg.get("more_body", False):
                break
        data = bytes(buf)
        exchange = str(uuid4())
        tool = self.paths[scope["path"]]
        method, path = scope["method"], scope["path"]
        query = scope["query_string"].decode("latin-1")
        label = f"{method} {path}"
        call_id = hdr.get("x-poc-call", "")
        direction = "request"
        rpc_method = None
        rpc_id = None
        if self.target.endswith("_mcp"):
            try:
                request = json.loads(data)
            except (TypeError, ValueError):
                request = None
            if isinstance(request, dict):
                rpc_method = request.get("method")
                rpc_id = request.get("id")
                params = request.get("params")
                if not isinstance(params, dict):
                    params = {}
                tool = params.get("name") or ""
                meta = params.get("_meta")
                if isinstance(meta, dict) and isinstance(meta.get("pocCallId"), str):
                    call_id = meta["pocCallId"]
                if rpc_method:
                    label = str(rpc_method) + (f" · {tool}" if tool else "")
                    if rpc_id is None:
                        direction = "notification"

        def emit(src, dst, kind, title, payload):
            record(run, int(turn), "sequence", "message", {
                "source": src, "target": dst, "direction": kind, "label": title,
                "payload": payload, "call_id": call_id, "exchange_id": exchange,
                "tool": tool, "rpc_method": rpc_method, "rpc_id": rpc_id,
            })

        req_body = body_fields(data)
        emit(self.source, self.target, direction, label, {
            "method": method, "path": path, "query": query, "headers": req_headers, **req_body,
        })
        replayed = False
        res_headers, res_buf = [], bytearray()
        status = 0

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": data, "more_body": False}

        async def capture(msg):
            nonlocal res_headers, status
            if msg["type"] == "http.response.start":
                res_headers = header_pairs(msg["headers"])
                status = msg["status"]
            if msg["type"] == "http.response.body":
                res_buf.extend(msg.get("body", b""))
                if not msg.get("more_body", False):
                    res_body = body_fields(res_buf)
                    emit(self.target, self.source, "response", f"{status} · {label}", {
                        "status": status, "headers": res_headers, **res_body,
                    })
                    if self.combined:
                        response_headers = {k.lower(): v for k, v in res_headers}
                        event = {
                            "tool": tool, "method": method, "path": path, "query": query,
                            "request_headers": hdr, "request_header_pairs": req_headers, "status": status,
                            "response_headers": response_headers, "response_header_pairs": res_headers,
                            "call_id": call_id, "exchange_id": exchange,
                            "x_correlator": response_headers.get("x-correlator"),
                        }
                        for prefix, fields in [("request", req_body), ("response", res_body)]:
                            event.update({f"{prefix}_{key}": val for key, val in fields.items()})
                        record(run, int(turn), "network", "http", event)
            await send(msg)

        await self.app(scope, replay, capture)
