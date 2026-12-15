"""Spike: the LLM gateway the desktop coding agent talks to (coding-agent plan, phase 0).

The Claude Agent SDK's engine is pointed here with ANTHROPIC_BASE_URL and a token in
ANTHROPIC_AUTH_TOKEN (sent as "Authorization: Bearer"). The gateway holds the real Anthropic key,
checks the token, allows a short list of models, stops at a spend cap, streams the answer through
byte for byte and records usage and cost per call. Nothing here ships: the production gateway
will live in backend/app/api/v1/ with device tokens, budgets per person and the audit log.

Environment
  ANTHROPIC_API_KEY   the server's key (never sent to clients)
  ANTHROPIC_WORKSPACE_ID  sent as anthropic-workspace-id (an org-wide key needs it)
  SPIKE_TOKEN         the bearer token clients must send
  SPIKE_BUDGET_USD    hard cap for the whole spike (default 20)
  SPIKE_LOG           JSON-lines usage log (default /tmp/gateway-usage.jsonl)
  SPIKE_FAKE          "1": answer from a canned stream instead of Anthropic (load test)
  UPSTREAM            default https://api.anthropic.com

Run: uvicorn gateway:app --host 127.0.0.1 --port 18089
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

UPSTREAM = os.environ.get("UPSTREAM", "https://api.anthropic.com").rstrip("/")
TOKEN = os.environ.get("SPIKE_TOKEN", "")
BUDGET = float(os.environ.get("SPIKE_BUDGET_USD", "20"))
LOG = os.environ.get("SPIKE_LOG", "/tmp/gateway-usage.jsonl")
FAKE = os.environ.get("SPIKE_FAKE") == "1"
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
# USD per million tokens: input, output, cache read, cache write (backend/app/agent/pricing.py)
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
# Request headers passed upstream unchanged; everything else (auth, host, cookies) is dropped.
FORWARD = ("anthropic-version", "anthropic-beta", "content-type", "accept", "x-stainless-helper-method")
# Response headers passed back (retry hints, rate limits, request id).
BACK = ("content-type", "request-id", "x-should-retry", "retry-after")

app = FastAPI()
client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=600, write=60, pool=10))
spent = 0.0
lock = asyncio.Lock()


def cost(model: str, usage: dict[str, Any]) -> float:
    p_in, p_out, p_read, p_write = next(
        (p for prefix, p in PRICES.items() if model.startswith(prefix)), PRICES["claude-opus-5-5"]
    )
    return (
        int(usage.get("input_tokens") or 0) * p_in
        + int(usage.get("output_tokens") or 0) * p_out
        + int(usage.get("cache_read_input_tokens") or 0) * p_read
        + int(usage.get("cache_creation_input_tokens") or 0) * p_write
    ) / 1_000_000


def upstream_auth() -> dict[str, str]:
    auth = {"x-api-key": os.environ["ANTHROPIC_API_KEY"]}
    if os.environ.get("ANTHROPIC_WORKSPACE_ID"):
        auth["anthropic-workspace-id"] = os.environ["ANTHROPIC_WORKSPACE_ID"]
    return auth


def error(status: int, kind: str, message: str) -> JSONResponse:
    # The shape Anthropic's API uses, so the engine shows the message instead of failing oddly.
    return JSONResponse({"type": "error", "error": {"type": kind, "message": message}}, status_code=status)


async def record(entry: dict[str, Any]) -> None:
    global spent
    async with lock:
        spent += entry.get("cost_usd", 0.0)
        entry["spent_usd"] = round(spent, 4)
        with open(LOG, "a") as f:
            f.write(json.dumps(entry) + "\n")


def authorised(request: Request) -> bool:
    auth = request.headers.get("authorization", "")
    given = auth[7:] if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
    return bool(TOKEN) and hmac.compare_digest(given, TOKEN)


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"ok": True, "spent_usd": round(spent, 4), "budget_usd": BUDGET, "fake": FAKE}


async def fake_stream(model: str) -> AsyncIterator[bytes]:
    """A canned answer: ~2 s of 40 small deltas, like a short model reply."""

    def ev(name: str, data: dict[str, Any]) -> bytes:
        return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()

    usage = {"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": 20000}
    yield ev("message_start", {"type": "message_start", "message": {"id": "msg_fake", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None, "usage": usage}})
    yield ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
    for i in range(40):
        await asyncio.sleep(0.05)
        yield ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": f"word{i} "}})
    yield ev("content_block_stop", {"type": "content_block_stop", "index": 0})
    yield ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 40}})
    yield ev("message_stop", {"type": "message_stop"})


@app.post("/v1/messages/count_tokens")
async def count_tokens(request: Request) -> Response:
    if not authorised(request):
        return error(401, "authentication_error", "Not signed in to the COS gateway.")
    body = await request.body()
    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD}
    headers.update(upstream_auth())
    r = await client.post(f"{UPSTREAM}/v1/messages/count_tokens", content=body, headers=headers)
    return Response(r.content, status_code=r.status_code, headers={k: v for k, v in r.headers.items() if k.lower() in BACK})


@app.post("/v1/messages")
async def messages(request: Request) -> Response:
    started = time.monotonic()
    if not authorised(request):
        return error(401, "authentication_error", "Not signed in to the COS gateway.")
    if spent >= BUDGET:
        return error(429, "rate_limit_error", f"The spike budget of ${BUDGET:.2f} is used up.")
    body = await request.body()
    try:
        req = json.loads(body)
    except ValueError:
        return error(400, "invalid_request_error", "The request body is not JSON.")
    model = str(req.get("model", ""))
    if not model.startswith(MODELS):
        await record({"ts": time.time(), "refused_model": model})
        return error(403, "permission_error", f"Model {model!r} is not allowed by COS policy.")
    stream = bool(req.get("stream"))
    entry: dict[str, Any] = {"ts": time.time(), "model": model, "stream": stream, "beta": request.headers.get("anthropic-beta", "")}

    if FAKE:
        async def fake() -> AsyncIterator[bytes]:
            async for chunk in fake_stream(model):
                yield chunk
            entry.update(cost_usd=0.0, seconds=round(time.monotonic() - started, 3))
            await record(entry)
        return StreamingResponse(fake(), media_type="text/event-stream")

    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD}
    headers.update(upstream_auth())
    # Uncompressed, so the stream is relayed as sent and its usage events can be read.
    headers["accept-encoding"] = "identity"
    upstream = client.build_request("POST", f"{UPSTREAM}/v1/messages", content=body, headers=headers)
    r = await client.send(upstream, stream=True)
    back = {k: v for k, v in r.headers.items() if k.lower() in BACK or k.lower().startswith("anthropic-ratelimit")}

    if r.status_code != 200 or not stream:
        data = await r.aread()
        await r.aclose()
        usage: dict[str, Any] = {}
        if r.status_code == 200:
            usage = json.loads(data).get("usage") or {}
        entry.update(status=r.status_code, usage=usage, cost_usd=cost(model, usage), seconds=round(time.monotonic() - started, 3))
        await record(entry)
        return Response(data, status_code=r.status_code, headers=back)

    async def relay() -> AsyncIterator[bytes]:
        usage: dict[str, Any] = {}
        first = None
        buf = b""
        try:
            async for chunk in r.aiter_raw():
                if first is None:
                    first = time.monotonic() - started
                yield chunk  # unchanged: pings, events and errors pass through as sent
                buf += chunk
                while b"\n\n" in buf:
                    event, buf = buf.split(b"\n\n", 1)
                    for line in event.split(b"\n"):
                        if not line.startswith(b"data: "):
                            continue
                        try:
                            data = json.loads(line[6:])
                        except ValueError:
                            continue
                        if data.get("type") == "message_start":
                            usage.update(data["message"].get("usage") or {})
                        elif data.get("type") == "message_delta":
                            usage.update({k: v for k, v in (data.get("usage") or {}).items() if v is not None})
        finally:
            await r.aclose()
            entry.update(status=200, usage=usage, cost_usd=cost(model, usage), first_byte_s=round(first or 0, 3), seconds=round(time.monotonic() - started, 3))
            await record(entry)

    return StreamingResponse(relay(), status_code=200, headers=back, media_type="text/event-stream")


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def other(path: str, request: Request) -> Response:
    # Anything else the engine asks for is refused and logged, to learn what it needs.
    await record({"ts": time.time(), "refused_path": f"{request.method} /{path}"})
    return error(404, "not_found_error", "Not available through the COS gateway.")
