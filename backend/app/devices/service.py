"""Device registry: pairing codes, Ed25519 challenge-response auth, short-lived device tokens,
and revocation.

Flow:
1. The CEO (signed in on web or desktop) creates a pairing code: 8 characters, valid
   10 minutes, single use.
2. The device generates an Ed25519 key pair, keeps the private key in the OS keychain and
   calls /devices/pair with the code and its public key.
3. To connect, the device asks for a nonce, signs `cos-device-auth:<device_id>:<nonce>` and
   exchanges the signature for a 15-minute token used on the device WebSocket.
4. Revoking a device deletes its tokens and closes its socket immediately.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.writer import write_audit
from app.auth.sessions import revoke_device_sessions
from app.db.models import Device
from app.realtime.bus import mark_offline, publish_device, publish_user

PAIRING_TTL_SECONDS = 600
CHALLENGE_TTL_SECONDS = 120
TOKEN_TTL_SECONDS = 900
MAX_ACTIVE_CODES = 5
PLATFORMS = {"macos", "windows", "linux", "android", "ios", "wearos"}
KINDS = {"desktop", "mobile", "watch"}
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L


class DeviceError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def auth_message(device_id: uuid.UUID | str, nonce: str) -> bytes:
    return f"cos-device-auth:{device_id}:{nonce}".encode()


def normalise_code(code: str) -> str:
    return code.strip().upper().replace("-", "").replace(" ", "")


async def create_pairing_code(redis: Redis, principal_id: uuid.UUID) -> tuple[str, int]:
    counter = f"paircount:{principal_id}"
    active = await redis.incr(counter)
    if active == 1:
        await redis.expire(counter, PAIRING_TTL_SECONDS)
    if active > MAX_ACTIVE_CODES:
        raise DeviceError(429, "Too many pairing codes; wait a few minutes.")
    code = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    await redis.set(f"pair:{code}", str(principal_id), ex=PAIRING_TTL_SECONDS)
    return f"{code[:4]}-{code[4:]}", PAIRING_TTL_SECONDS


def _public_key(b64: str) -> Ed25519PublicKey:
    try:
        raw = base64.b64decode(b64, validate=True)
        return Ed25519PublicKey.from_public_bytes(raw)
    except Exception as exc:
        raise DeviceError(422, "public_key must be a base64 raw 32-byte Ed25519 key") from exc


async def pair_device(
    db: AsyncSession,
    redis: Redis,
    *,
    code: str,
    name: str,
    platform: str,
    kind: str,
    public_key: str,
    app_version: str | None,
    capabilities: dict[str, Any],
) -> Device:
    if platform not in PLATFORMS or kind not in KINDS:
        raise DeviceError(422, "unsupported platform or kind")
    _public_key(public_key)
    principal = await redis.getdel(f"pair:{normalise_code(code)}")
    if principal is None:
        raise DeviceError(400, "invalid or expired pairing code")
    return await register_device(
        db,
        redis,
        principal_id=uuid.UUID(str(principal)),
        name=name,
        platform=platform,
        kind=kind,
        public_key=public_key,
        app_version=app_version,
        capabilities=capabilities,
        method="code",
    )


async def register_device(
    db: AsyncSession,
    redis: Redis,
    *,
    principal_id: uuid.UUID,
    name: str,
    platform: str,
    kind: str,
    public_key: str,
    app_version: str | None,
    capabilities: dict[str, Any],
    method: str,
) -> Device:
    if platform not in PLATFORMS or kind not in KINDS:
        raise DeviceError(422, "unsupported platform or kind")
    _public_key(public_key)
    device = Device(
        principal_id=principal_id,
        name=name[:128],
        platform=platform,
        kind=kind,
        public_key=public_key,
        app_version=app_version,
        capabilities=capabilities,
        status="active",
    )
    db.add(device)
    await db.flush()
    await write_audit(
        db,
        action="device.paired",
        actor_type="user",
        actor_id=str(device.principal_id),
        principal_id=device.principal_id,
        target=str(device.id),
        details={"name": device.name, "platform": platform, "kind": kind, "method": method},
    )
    await db.commit()
    await publish_user(
        redis,
        device.principal_id,
        "device.status",
        {"device_id": str(device.id), "online": False, "paired": True},
    )
    return device


async def create_challenge(db: AsyncSession, redis: Redis, device_id: uuid.UUID) -> str:
    device = await db.get(Device, device_id)
    if device is None or device.status != "active":
        raise DeviceError(404, "unknown or revoked device")
    nonce = secrets.token_urlsafe(32)
    await redis.set(f"devchal:{device_id}:{nonce}", "1", ex=CHALLENGE_TTL_SECONDS)
    return nonce


async def issue_token(
    db: AsyncSession, redis: Redis, device_id: uuid.UUID, nonce: str, signature_b64: str
) -> str:
    device = await db.get(Device, device_id)
    if device is None or device.status != "active":
        raise DeviceError(404, "unknown or revoked device")
    if not await redis.getdel(f"devchal:{device_id}:{nonce}"):
        raise DeviceError(401, "challenge expired or already used")
    try:
        signature = base64.b64decode(signature_b64, validate=True)
        _public_key(device.public_key).verify(signature, auth_message(device_id, nonce))
    except (InvalidSignature, ValueError) as exc:
        raise DeviceError(401, "bad signature") from exc
    token = secrets.token_urlsafe(32)
    record = json.dumps({"device_id": str(device.id), "principal_id": str(device.principal_id)})
    await redis.set(f"devtok:{_hash(token)}", record, ex=TOKEN_TTL_SECONDS)
    await redis.sadd(f"devtoks:{device.id}", _hash(token))
    await redis.expire(f"devtoks:{device.id}", TOKEN_TTL_SECONDS)
    return token


async def verify_token(redis: Redis, token: str) -> dict[str, str] | None:
    raw = await redis.get(f"devtok:{_hash(token)}")
    return json.loads(raw) if raw else None


async def revoke_device(db: AsyncSession, redis: Redis, device: Device, actor_id: str) -> None:
    device.status = "revoked"
    device.revoked_at = datetime.now(timezone.utc)
    hashes = await redis.smembers(f"devtoks:{device.id}")
    if hashes:
        await redis.delete(*[f"devtok:{h!s}" for h in hashes])
    await redis.delete(f"devtoks:{device.id}")
    await revoke_device_sessions(redis, device.id)
    await write_audit(
        db,
        action="device.revoked",
        actor_type="user",
        actor_id=actor_id,
        principal_id=device.principal_id,
        target=str(device.id),
    )
    await db.commit()
    await publish_device(redis, device.id, {"type": "revoke"})
    await mark_offline(redis, device.id)
    await publish_user(
        redis,
        device.principal_id,
        "device.status",
        {"device_id": str(device.id), "online": False, "revoked": True},
    )


HANDOFF_TTL_SECONDS = 60


async def device_from_bearer(db: AsyncSession, redis: Redis, header: str | None) -> Device:
    """Resolve `Authorization: Bearer <device access token>` to an active device."""
    if not header or not header.lower().startswith("bearer "):
        raise DeviceError(401, "missing device token")
    record = await verify_token(redis, header[7:].strip())
    if record is None:
        raise DeviceError(401, "invalid or expired device token")
    device = await db.get(Device, uuid.UUID(record["device_id"]))
    if device is None or device.status != "active":
        raise DeviceError(403, "device revoked")
    return device


async def create_handoff(redis: Redis, device: Device) -> str:
    code = secrets.token_urlsafe(24)
    record = json.dumps({"device_id": str(device.id), "principal_id": str(device.principal_id)})
    await redis.set(f"handoff:{_hash(code)}", record, ex=HANDOFF_TTL_SECONDS)
    return code


async def redeem_handoff(redis: Redis, code: str) -> dict[str, str] | None:
    if not code or len(code) > 128:
        return None
    raw = await redis.getdel(f"handoff:{_hash(code)}")
    return json.loads(raw) if raw else None
