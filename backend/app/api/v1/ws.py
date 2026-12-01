"""WebSockets.

/api/v1/ws          — signed-in surfaces (web, desktop UI, mobile). Session cookie auth plus an
                      Origin check (blocks cross-site WebSocket hijacking). Server → client
                      events: task.updated, task.event, approval.created, notification,
                      device.status.
/api/v1/devices/ws  — device runtimes. `Authorization: Bearer <device token>`. Carries tool
                      calls to the device and results, presence, hello and the kill switch back.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from redis.asyncio import Redis

from app.api.deps import RedisDep, SettingsDep, session_store
from app.auth.access import client_allowed
from app.auth.mfa import mfa_required
from app.core.config import Settings
from app.db.models import Device
from app.db.session import get_sessionmaker
from app.devices.service import verify_token
from app.realtime.bus import (
    claim_call,
    deliver_tool_result,
    device_channel,
    mark_offline,
    mark_online,
    publish_user,
    user_channel,
)
from app.taskengine.enqueue import celery_enqueue
from app.taskengine.service import TaskService

log = logging.getLogger(__name__)
router = APIRouter(tags=["realtime"])

MAX_MESSAGE_BYTES = 1_000_000
# Device tool results: only for calls dispatched to that device, size-capped, rate-limited.
# Images (screenshots) are bounded by MAX_MESSAGE_BYTES; everything else by this cap.
MAX_RESULT_TEXT_BYTES = 256 * 1024
MAX_RESULTS_PER_MINUTE = 600
HEARTBEAT_SECONDS = 30
RECHECK_SECONDS = 300

OnMessage = Callable[[dict[str, Any]], Awaitable[None]]
OnTick = Callable[[], Awaitable[bool]]  # return False to close


def origin_allowed(origin: str, settings: Settings) -> bool:
    allowed = urlsplit(settings.public_base_url)
    got = urlsplit(origin)
    return (got.scheme, got.netloc) == (allowed.scheme, allowed.netloc)


async def _pump(
    websocket: WebSocket,
    redis: Redis,
    channel: str,
    on_message: OnMessage,
    on_tick: OnTick,
    on_channel: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
) -> None:
    """Forward channel messages to the socket and socket messages to `on_message` until either
    side closes. `on_channel` may intercept a channel message (return False to close)."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)

    async def forward() -> None:
        last_tick = time.monotonic()
        while True:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg is not None:
                data = msg["data"]
                text = data if isinstance(data, str) else data.decode()
                if on_channel is not None and not await on_channel(json.loads(text)):
                    return
                await websocket.send_text(text)
            if time.monotonic() - last_tick >= HEARTBEAT_SECONDS:
                last_tick = time.monotonic()
                if not await on_tick():
                    return
                await websocket.send_text(json.dumps({"type": "ping"}))

    async def receive() -> None:
        while True:
            text = await websocket.receive_text()
            if len(text) > MAX_MESSAGE_BYTES:
                continue
            try:
                message = json.loads(text)
            except ValueError:
                continue
            if isinstance(message, dict):
                await on_message(message)

    tasks = {asyncio.create_task(forward()), asyncio.create_task(receive())}
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in done:
            exc = t.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect):
                log.warning("websocket closed with error", extra={"err": repr(exc)[:200]})
    finally:
        for t in tasks:
            t.cancel()
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
        with contextlib.suppress(Exception):
            await websocket.close()


@router.websocket("/ws")
async def user_ws(websocket: WebSocket, redis: RedisDep, settings: SettingsDep) -> None:
    origin = websocket.headers.get("origin")
    if origin and not origin_allowed(origin, settings):
        await websocket.close(code=4403)
        return
    store = session_store(redis, settings)
    session_id = websocket.cookies.get(settings.session_cookie_name)
    session = await store.get(session_id) if session_id else None
    if session is not None and not client_allowed(
        settings, session.device_id, session.admin, "/api/v1/ws"
    ):
        session = None
    if (
        session is not None
        and not session.mfa
        and mfa_required(settings, "admin" if session.admin else "member")
    ):
        session = None
    if session is None or session_id is None:
        await websocket.close(code=4401)
        return
    await websocket.accept()

    async def on_message(message: dict[str, Any]) -> None:
        if message.get("type") == "ping":
            await websocket.send_text(json.dumps({"type": "pong"}))

    async def on_tick() -> bool:
        return await store.get(session_id) is not None  # signed out elsewhere → close

    await _pump(websocket, redis, user_channel(session.principal_id), on_message, on_tick)


def _text_size(value: Any) -> int:
    """Serialized size, not counting base64 image data (bounded by MAX_MESSAGE_BYTES)."""

    def strip(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: ("" if k == "data" else strip(x)) for k, x in v.items()}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return v

    return len(json.dumps(strip(value), default=str))


def _result_payload(message: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "ok": bool(message.get("ok")),
        "output": message.get("output"),
        "error": str(message["error"])[:2_000] if message.get("error") is not None else None,
    }
    if _text_size(payload["output"]) > MAX_RESULT_TEXT_BYTES:
        return {"ok": False, "output": None, "error": "the device result was too large"}
    return payload


async def _result_allowed(redis: Redis, device_id: uuid.UUID) -> bool:
    key = f"devresrate:{device_id}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, 60)
    return int(count) <= MAX_RESULTS_PER_MINUTE


@router.websocket("/devices/ws")
async def device_ws(websocket: WebSocket, redis: RedisDep) -> None:
    auth = websocket.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    record = await verify_token(redis, token) if token else None
    if record is None:
        await websocket.close(code=4401)
        return
    device_id = uuid.UUID(record["device_id"])
    principal_id = uuid.UUID(record["principal_id"])
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        device = await db.get(Device, device_id)
        if device is None or device.status != "active":
            await websocket.close(code=4403)
            return
        device.last_seen_at = datetime.now(timezone.utc)
        device_name = device.name
        await db.commit()

    await websocket.accept()
    await mark_online(redis, device_id)
    await publish_user(
        redis, principal_id, "device.status", {"device_id": str(device_id), "online": True}
    )
    last_check = time.monotonic()

    async def on_message(message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "tool_result" and isinstance(message.get("call_id"), str):
            call_id = message["call_id"][:64]
            if not await _result_allowed(redis, device_id):
                log.warning("device tool results rate-limited", extra={"device": str(device_id)})
                return
            if not await claim_call(redis, call_id, device_id):
                log.warning("unexpected tool_result dropped", extra={"device": str(device_id)})
                return
            await deliver_tool_result(redis, call_id, _result_payload(message))
        elif kind == "ping":
            await mark_online(redis, device_id)
            await websocket.send_text(json.dumps({"type": "pong"}))
        elif kind == "hello":
            async with sessionmaker() as db:
                d = await db.get(Device, device_id)
                if d is not None:
                    if isinstance(message.get("app_version"), str):
                        d.app_version = message["app_version"][:32]
                    if isinstance(message.get("capabilities"), dict):
                        d.capabilities = message["capabilities"]
                    await db.commit()
        elif kind == "stop_all":
            # Kill switch pressed on this device: pause every task, stop every device.
            async with sessionmaker() as db:
                await TaskService(db, redis, celery_enqueue).stop_all(
                    principal_id, reason=f"stop pressed on {device_name}"
                )

    async def on_tick() -> bool:
        nonlocal last_check
        await mark_online(redis, device_id)
        if time.monotonic() - last_check < RECHECK_SECONDS:
            return True
        last_check = time.monotonic()
        async with sessionmaker() as db:
            d = await db.get(Device, device_id)
            if d is not None:
                d.last_seen_at = datetime.now(timezone.utc)
                await db.commit()
            return d is not None and d.status == "active"

    async def on_channel(message: dict[str, Any]) -> bool:
        if message.get("type") == "revoke":
            with contextlib.suppress(Exception):
                await websocket.send_text(json.dumps({"type": "revoke"}))
            return False
        return True

    try:
        await _pump(websocket, redis, device_channel(device_id), on_message, on_tick, on_channel)
    finally:
        await mark_offline(redis, device_id)
        await publish_user(
            redis, principal_id, "device.status", {"device_id": str(device_id), "online": False}
        )
        async with sessionmaker() as db:
            d = await db.get(Device, device_id)
            if d is not None:
                d.last_seen_at = datetime.now(timezone.utc)
                await db.commit()
