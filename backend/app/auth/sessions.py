"""Server-side sessions in Redis. The browser holds only an opaque random id (256 bits) in an
httpOnly cookie; Redis keys use a hash of that id so a Redis dump does not expose live session ids.

Lifetimes: a session ends after `idle_seconds` without use (the Redis key's expiry, extended on
each use) and in any case `ttl_seconds` after it was created. Browser workspace sessions (not
admin, not desktop) skip the idle limit unless `idle_browser_members` is set: a browser tab records
Teams calls only while it stays signed in. `auth_at` records the last time the
person proved who they are (sign-in or re-check), for step-up on sensitive actions."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from dataclasses import asdict, dataclass, replace

from redis.asyncio import Redis


@dataclass(frozen=True)
class SessionData:
    principal_id: str
    csrf_token: str
    # Set for sessions opened through a paired desktop app (device-bound); None for browsers.
    device_id: str | None = None
    # Role at sign-in. Admin sessions may use the website; see app.auth.access.client_allowed.
    admin: bool = False
    created_at: float = 0.0
    auth_at: float = 0.0
    # The second sign-in step was completed, or the account has none (yet).
    mfa: bool = False
    # Last time the expiry was extended (written at most once a minute).
    seen_at: float = 0.0

    @property
    def principal_uuid(self) -> uuid.UUID:
        return uuid.UUID(self.principal_id)


def _key(session_id: str) -> str:
    return "session:" + hashlib.sha256(session_id.encode()).hexdigest()


class SessionStore:
    def __init__(
        self,
        redis: Redis,
        ttl_seconds: int,
        idle_seconds: int | None = None,
        *,
        idle_browser_members: bool = True,
    ) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._idle = min(idle_seconds or ttl_seconds, ttl_seconds)
        self._idle_browser_members = idle_browser_members

    def idle_applies(self, data: SessionData) -> bool:
        """Whether this session ends after the idle window (else only at the absolute limit)."""
        return data.admin or data.device_id is not None or self._idle_browser_members

    def _expiry(self, data: SessionData, now: float) -> int:
        remaining = int(data.created_at + self._ttl - now)
        idle = self._idle if self.idle_applies(data) else self._ttl
        return max(1, min(idle, remaining))

    async def _write(self, session_id: str, data: SessionData, now: float) -> None:
        expiry = self._expiry(data, now)
        await self._redis.set(_key(session_id), json.dumps(asdict(data)), ex=expiry)

    async def create(
        self,
        principal_id: uuid.UUID,
        *,
        device_id: uuid.UUID | str | None = None,
        admin: bool = False,
        mfa: bool = False,
    ) -> tuple[str, SessionData]:
        session_id = secrets.token_urlsafe(32)
        now = time.time()
        data = SessionData(
            principal_id=str(principal_id),
            csrf_token=secrets.token_urlsafe(32),
            device_id=str(device_id) if device_id else None,
            admin=admin,
            created_at=now,
            auth_at=now,
            mfa=mfa,
            seen_at=now,
        )
        await self._write(session_id, data, now)
        # Index sessions per principal so an admin can sign someone out everywhere.
        await self._redis.sadd(_index(principal_id), _key(session_id))
        await self._redis.expire(_index(principal_id), self._ttl)
        if device_id:
            # ...and per device, so revoking a device ends its sessions too.
            await self._redis.sadd(_device_index(device_id), _key(session_id))
            await self._redis.expire(_device_index(device_id), self._ttl)
        return session_id, data

    async def get(self, session_id: str, *, touch: bool = True) -> SessionData | None:
        if not session_id or len(session_id) > 128:
            return None
        raw = await self._redis.get(_key(session_id))
        if raw is None:
            return None
        loaded = json.loads(raw)
        data = SessionData(**{k: v for k, v in loaded.items() if k in _FIELDS})
        now = time.time()
        if not data.created_at or now - data.created_at >= self._ttl:
            await self.delete(session_id)
            return None
        if touch and now - data.seen_at >= 60:
            data = replace(data, seen_at=now)
            await self._write(session_id, data, now)
        return data

    async def update(self, session_id: str, data: SessionData) -> SessionData:
        """Save changes to a live session (e.g. after the second step or a re-check)."""
        now = time.time()
        data = replace(data, seen_at=now)
        await self._write(session_id, data, now)
        return data

    async def restore(self, session_id: str, data: SessionData) -> None:
        """Re-create one session (same id and CSRF token) after signing out everywhere else."""
        await self._write(session_id, data, time.time())
        principal_id = uuid.UUID(data.principal_id)
        await self._redis.sadd(_index(principal_id), _key(session_id))
        await self._redis.expire(_index(principal_id), self._ttl)

    async def delete(self, session_id: str) -> None:
        await self._redis.delete(_key(session_id))


def _index(principal_id: uuid.UUID | str) -> str:
    return f"sessions:{principal_id}"


def _device_index(device_id: uuid.UUID | str) -> str:
    return f"devsessions:{device_id}"


_FIELDS = set(SessionData.__dataclass_fields__)


async def revoke_device_sessions(redis: Redis, device_id: uuid.UUID | str) -> int:
    """End every session opened through this device (on revoke)."""
    keys = list(await redis.smembers(_device_index(device_id)))
    removed = int(await redis.delete(*keys)) if keys else 0
    await redis.delete(_device_index(device_id))
    return removed


async def revoke_all_sessions(redis: Redis, principal_id: uuid.UUID | str) -> int:
    """Sign a principal out of every browser and desktop UI. Returns live sessions removed."""
    keys = list(await redis.smembers(_index(principal_id)))
    removed = int(await redis.delete(*keys)) if keys else 0
    await redis.delete(_index(principal_id))
    return removed
