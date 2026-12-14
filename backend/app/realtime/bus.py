"""Realtime fan-out over Redis, so API processes (which hold WebSockets) and Celery workers
(which run tasks) can talk to each other.

- User events: channel `events:<principal_id>` → every open dashboard/desktop/phone/watch.
- Device messages: channel `device:<device_id>` → the WebSocket of that device.
- Device tool calls: request published to the device channel, result returned on a Redis list
  `devresult:<call_id>` that the caller waits on (BLPOP, in short steps), with a timeout.
  `devcall:<call_id>` records which device the call went to, so only that device can answer it
  (once).
- Approved calls carry a server-signed `_approval` (app.devices.approvals) that the device
  verifies; every other key starting with "_" is stripped from the input.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from redis.asyncio import Redis

from app.core.redis import blpop_wait
from app.devices.approvals import ApprovalKeyUnavailable, sign_approval, strip_private

log = logging.getLogger(__name__)
PRESENCE_TTL_SECONDS = 90
RESULT_TTL_SECONDS = 300
CALL_GRACE_SECONDS = 60


class DeviceOffline(Exception):
    pass


class DeviceTimeout(Exception):
    pass


def user_channel(principal_id: uuid.UUID | str) -> str:
    return f"events:{principal_id}"


def device_channel(device_id: uuid.UUID | str) -> str:
    return f"device:{device_id}"


def _dump(message: dict[str, Any]) -> str:
    return json.dumps(message, default=str, separators=(",", ":"))


async def publish_user(redis: Redis, principal_id: uuid.UUID | str, type_: str, data: Any) -> None:
    await redis.publish(user_channel(principal_id), _dump({"type": type_, "data": data}))


async def publish_device(redis: Redis, device_id: uuid.UUID | str, message: dict[str, Any]) -> None:
    await redis.publish(device_channel(device_id), _dump(message))


# --- presence ------------------------------------------------------------------------
async def mark_online(redis: Redis, device_id: uuid.UUID | str) -> None:
    await redis.set(f"presence:{device_id}", "1", ex=PRESENCE_TTL_SECONDS)


async def mark_offline(redis: Redis, device_id: uuid.UUID | str) -> None:
    await redis.delete(f"presence:{device_id}")


async def is_online(redis: Redis, device_id: uuid.UUID | str) -> bool:
    return bool(await redis.exists(f"presence:{device_id}"))


# --- device tool RPC -----------------------------------------------------------------
def call_key(call_id: str) -> str:
    return f"devcall:{call_id}"


async def call_device_tool(
    redis: Redis,
    device_id: uuid.UUID | str,
    tool: str,
    tool_input: dict[str, Any],
    *,
    task_id: uuid.UUID | str | None = None,
    timeout: int = 120,
    approval_id: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    """Ask a connected device to run one of its tools and wait for the result.

    `approval_id` (the CEO's executed approval for this call, or the task's ask_once grant)
    is sent as a signed `_approval` bound to this device, tool and exact input. The approvals
    executor still passes it as `tool_input["_approval_id"]`; that is accepted here only
    because model-written input never reaches this function with "_" keys (they are stripped
    in app.taskengine.device_tools)."""
    legacy = tool_input.get("_approval_id")
    if approval_id is None and isinstance(legacy, str) and legacy:
        approval_id = legacy
    clean = strip_private(tool_input)
    if not await is_online(redis, device_id):
        raise DeviceOffline(str(device_id))
    payload = dict(clean)
    if approval_id is not None:
        try:
            payload["_approval"] = sign_approval(
                approval_id=approval_id, device_id=device_id, tool=tool, tool_input=clean
            )
        except ApprovalKeyUnavailable:
            log.error("cannot sign device approvals: no approval signing key configured")
    call_id = uuid.uuid4().hex
    await redis.set(call_key(call_id), str(device_id), ex=timeout + CALL_GRACE_SECONDS)
    await publish_device(
        redis,
        device_id,
        {
            "type": "tool_call",
            "call_id": call_id,
            "tool": tool,
            "input": payload,
            "task_id": str(task_id) if task_id else None,
        },
    )
    try:
        # Waits up to `timeout` in short steps (one long BLPOP outlives the client's 5 s
        # socket timeout and raises).
        result = await blpop_wait(redis, f"devresult:{call_id}", timeout)
    finally:
        await redis.delete(call_key(call_id))
    if result is None:
        raise DeviceTimeout(f"{tool} on {device_id}")
    return dict(json.loads(result[1]))


async def claim_call(redis: Redis, call_id: str, device_id: uuid.UUID | str) -> bool:
    """True once, for the device the call was dispatched to (later answers are dropped)."""
    key = call_key(call_id)
    owner = await redis.get(key)
    if owner is None:
        return False
    owner = owner.decode() if isinstance(owner, bytes) else str(owner)
    if owner != str(device_id):
        return False
    return bool(await redis.delete(key))


async def deliver_tool_result(redis: Redis, call_id: str, payload: dict[str, Any]) -> None:
    key = f"devresult:{call_id}"
    await redis.rpush(key, _dump(payload))
    await redis.expire(key, RESULT_TTL_SECONDS)
