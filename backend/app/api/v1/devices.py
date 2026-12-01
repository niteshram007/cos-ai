"""Devices API.

CEO side (session): create pairing codes, list devices, revoke.
Device side (no session): pair with a code, then challenge → signed token for the WebSocket.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep, SettingsDep
from app.audit.writer import write_audit
from app.auth.access import check_sign_in, local_principal, normalise
from app.auth.mfa import mfa_enabled, verify_mfa
from app.auth.passwords import check_password, clear_failures, locked_out, record_failure
from app.db.models import AccessGrant, Device, Document
from app.devices.approvals import ApprovalKeyUnavailable, public_key_b64, public_key_or_none
from app.devices.service import (
    TOKEN_TTL_SECONDS,
    DeviceError,
    create_challenge,
    create_handoff,
    create_pairing_code,
    device_from_bearer,
    issue_token,
    pair_device,
    register_device,
    revoke_device,
)
from app.documents.service import file_response
from app.realtime.bus import is_online

router = APIRouter(prefix="/devices", tags=["devices"])
PAIR_ATTEMPTS_PER_MINUTE = 10


def _raise(exc: DeviceError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


def _paired(device: Device) -> dict[str, Any]:
    """Pairing answer: the device id and the server's approval-signing public key, which the
    runtime pins (trust on first use) to verify approved tool calls."""
    out: dict[str, Any] = {"device_id": str(device.id)}
    key = public_key_or_none()
    if key:
        out["approval_key"] = key
    return out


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
async def pair(body: PairIn, request: Request, db: DbDep, redis: RedisDep) -> dict[str, Any]:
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
    return _paired(device)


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


class PasswordPairIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    # Authenticator or recovery code, when the account has two-step verification.
    code: str | None = Field(default=None, max_length=32)
    name: str = Field(min_length=1, max_length=128)
    platform: Literal["macos", "windows", "linux", "android", "ios", "wearos"]
    kind: Literal["desktop", "mobile", "watch"]
    public_key: str = Field(min_length=40, max_length=64, description="base64 raw Ed25519 key")
    app_version: str | None = Field(default=None, max_length=32)
    capabilities: dict[str, Any] = Field(default_factory=dict)


@router.post("/pair-password", status_code=status.HTTP_201_CREATED)
async def pair_with_password(
    body: PasswordPairIn, request: Request, db: DbDep, redis: RedisDep, settings: SettingsDep
) -> dict[str, Any]:
    """Desktop sign-in: email + password both authenticate the person and pair this device."""
    if not settings.password_login_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "password sign-in is not enabled")
    client = request.client.host if request.client else "unknown"
    key = f"pairrate:{client}"
    if await redis.incr(key) == 1:
        await redis.expire(key, 60)
    if int(await redis.get(key) or 0) > PAIR_ATTEMPTS_PER_MINUTE:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts")
    email = normalise(body.email)
    if await locked_out(redis, email, client):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts; try again in 15 minutes"
        )
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == email))
    if (
        not await check_password(body.password, grant.password_hash if grant else None)
        or grant is None
    ):
        await record_failure(redis, email, client)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong email or password")
    allowed = await check_sign_in(db, settings, oid=None, email=email)
    if allowed is None:
        await db.rollback()
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this account is suspended")
    if mfa_enabled(allowed):
        if not body.code:
            await db.rollback()
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "mfa_required")
        if verify_mfa(allowed, body.code) is None:
            await db.rollback()
            await record_failure(redis, email, client)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong code")
    await clear_failures(redis, email, client)
    principal = await local_principal(db, allowed, email)
    principal.role = allowed.role
    allowed.principal_id = principal.id
    await write_audit(
        db,
        action="auth.sign_in",
        actor_type="user",
        actor_id=f"password:{email}",
        principal_id=principal.id,
        details={"method": "desktop_password" + ("+totp" if mfa_enabled(allowed) else "")},
    )
    try:
        device = await register_device(
            db,
            redis,
            principal_id=principal.id,
            name=body.name,
            platform=body.platform,
            kind=body.kind,
            public_key=body.public_key,
            app_version=body.app_version,
            capabilities=body.capabilities,
            method="password",
        )
    except DeviceError as exc:
        raise _raise(exc) from exc
    return _paired(device)


@router.get("/approval-key")
async def approval_key(request: Request, db: DbDep, redis: RedisDep) -> dict[str, str]:
    """Device-authenticated: the approval-signing public key, for devices paired before the
    key was returned at pairing (they pin it on first use)."""
    try:
        await device_from_bearer(db, redis, request.headers.get("authorization"))
    except DeviceError as exc:
        raise _raise(exc) from exc
    try:
        return {"approval_key": public_key_b64()}
    except ApprovalKeyUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "approval key not configured"
        ) from exc


@router.post("/{device_id}/session-handoff")
async def session_handoff(
    device_id: uuid.UUID, request: Request, db: DbDep, redis: RedisDep, settings: SettingsDep
) -> dict[str, Any]:
    """Device-authenticated: a one-time link that opens a device-bound session in the app's
    workspace window (see /auth/desktop)."""
    try:
        device = await device_from_bearer(db, redis, request.headers.get("authorization"))
    except DeviceError as exc:
        raise _raise(exc) from exc
    if device.id != device_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "token is for another device")
    code = await create_handoff(redis, device)
    base = settings.public_base_url.rstrip("/")
    return {"url": f"{base}/api/v1/auth/desktop?code={code}", "expires_in": 60}


@router.get("/documents/{document_id}")
async def device_document(
    document_id: uuid.UUID, request: Request, db: DbDep, redis: RedisDep
) -> Response:
    """Device-authenticated download, so a task on the desktop can work with an uploaded file."""
    try:
        device = await device_from_bearer(db, redis, request.headers.get("authorization"))
    except DeviceError as exc:
        raise _raise(exc) from exc
    doc = await db.get(Document, document_id)
    if doc is None or doc.principal_id != device.principal_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return await file_response(doc)
