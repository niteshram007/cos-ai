"""Devices API.

CEO side (session): create pairing codes, list devices, revoke.
Device side (no session): pair with a code, then challenge → signed token for the WebSocket.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep
from app.db.models import Device
from app.devices.service import (
    TOKEN_TTL_SECONDS,
    DeviceError,
    create_challenge,
    create_pairing_code,
    issue_token,
    pair_device,
    revoke_device,
)
from app.realtime.bus import is_online

router = APIRouter(prefix="/devices", tags=["devices"])
PAIR_ATTEMPTS_PER_MINUTE = 10


def _raise(exc: DeviceError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


async def _view(redis: Any, d: Device) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "name": d.name,
        "platform": d.platform,
        "kind": d.kind,
        "status": d.status,
        "online": d.status == "active" and await is_online(redis, d.id),
        "last_seen_at": d.last_seen_at.isoformat() if d.last_seen_at else None,
        "app_version": d.app_version,
        "created_at": d.created_at.isoformat(),
    }


@router.post("/pairing-codes", status_code=status.HTTP_201_CREATED)
async def new_pairing_code(session: CurrentSession, redis: RedisDep) -> dict[str, str]:
    try:
        code, ttl = await create_pairing_code(redis, session.principal_uuid)
    except DeviceError as exc:
        raise _raise(exc) from exc
    expires = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    return {"code": code, "expires_at": expires.isoformat()}


@router.get("")
async def list_devices(session: CurrentSession, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    rows = await db.scalars(
        select(Device)
        .where(Device.principal_id == session.principal_uuid)
        .order_by(Device.created_at.desc())
    )
    return {"devices": [await _view(redis, d) for d in rows]}


@router.delete("/{device_id}")
async def revoke(
    device_id: uuid.UUID, session: CurrentSession, db: DbDep, redis: RedisDep
) -> dict[str, str]:
    device = await db.scalar(
        select(Device).where(Device.id == device_id, Device.principal_id == session.principal_uuid)
    )
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
    if device.status != "revoked":
        await revoke_device(db, redis, device, actor_id=str(session.principal_uuid))
    return {"status": "revoked"}


# --- device side --------------------------------------------------------------------
class PairIn(BaseModel):
    code: str = Field(min_length=8, max_length=12)
    name: str = Field(min_length=1, max_length=128)
    platform: Literal["macos", "windows", "linux", "android", "ios", "wearos"]
    kind: Literal["desktop", "mobile", "watch"]
    public_key: str = Field(min_length=40, max_length=64, description="base64 raw Ed25519 key")
    app_version: str | None = Field(default=None, max_length=32)
    capabilities: dict[str, Any] = Field(default_factory=dict)


@router.post("/pair", status_code=status.HTTP_201_CREATED)
async def pair(body: PairIn, request: Request, db: DbDep, redis: RedisDep) -> dict[str, str]:
    client = request.client.host if request.client else "unknown"
    key = f"pairrate:{client}"
    attempts = await redis.incr(key)
    if attempts == 1:
        await redis.expire(key, 60)
    if attempts > PAIR_ATTEMPTS_PER_MINUTE:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many pairing attempts")
    try:
        device = await pair_device(
            db,
            redis,
            code=body.code,
            name=body.name,
            platform=body.platform,
            kind=body.kind,
            public_key=body.public_key,
            app_version=body.app_version,
            capabilities=body.capabilities,
        )
    except DeviceError as exc:
        raise _raise(exc) from exc
    return {"device_id": str(device.id)}


@router.post("/{device_id}/challenge")
async def challenge(device_id: uuid.UUID, db: DbDep, redis: RedisDep) -> dict[str, str]:
    try:
        return {"nonce": await create_challenge(db, redis, device_id)}
    except DeviceError as exc:
        raise _raise(exc) from exc


class TokenIn(BaseModel):
    nonce: str = Field(max_length=128)
    signature: str = Field(max_length=200)


@router.post("/{device_id}/token")
async def token(device_id: uuid.UUID, body: TokenIn, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    try:
        access = await issue_token(db, redis, device_id, body.nonce, body.signature)
    except DeviceError as exc:
        raise _raise(exc) from exc
    return {"access_token": access, "token_type": "bearer", "expires_in": TOKEN_TTL_SECONDS}
