"""Realtime fan-out over Redis, so API processes (which hold WebSockets) and Celery workers
(which run tasks) can talk to each other.

- User events: channel `events:<principal_id>` → every open dashboard/desktop/phone/watch.
- Device messages: channel `device:<device_id>` → the WebSocket of that device.
- Device tool calls: request published to the device channel, result returned on a Redis list
  `devresult:<call_id>` that the caller waits on (BLPOP), with a timeout.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from redis.asyncio import Redis

PRESENCE_TTL_SECONDS = 90
RESULT_TTL_SECONDS = 300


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
async def call_device_tool(
    redis: Redis,
    device_id: uuid.UUID | str,
    tool: str,
    tool_input: dict[str, Any],
    *,
    task_id: uuid.UUID | str | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Ask a connected device to run one of its tools and wait for the result."""
    if not await is_online(redis, device_id):
        raise DeviceOffline(str(device_id))
    call_id = uuid.uuid4().hex
    await publish_device(
        redis,
        device_id,
        {
            "type": "tool_call",
            "call_id": call_id,
            "tool": tool,
            "input": tool_input,
            "task_id": str(task_id) if task_id else None,
        },
    )
    result = await redis.blpop([f"devresult:{call_id}"], timeout=timeout)
    if result is None:
        raise DeviceTimeout(f"{tool} on {device_id}")
    return dict(json.loads(result[1]))


async def deliver_tool_result(redis: Redis, call_id: str, payload: dict[str, Any]) -> None:
    key = f"devresult:{call_id}"
    await redis.rpush(key, _dump(payload))
    await redis.expire(key, RESULT_TTL_SECONDS)
