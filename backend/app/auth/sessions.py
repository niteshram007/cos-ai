"""Server-side sessions in Redis. The browser holds only an opaque random id in an httpOnly cookie;
Redis keys use a hash of that id so a Redis dump does not expose live session ids."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import asdict, dataclass

from redis.asyncio import Redis


@dataclass(frozen=True)
class SessionData:
    principal_id: str
    csrf_token: str
    # Set for sessions opened through a paired desktop app (device-bound); None for browsers.
    device_id: str | None = None
    # Role at sign-in. Admin sessions may use the website; see app.auth.access.client_allowed.
    admin: bool = False

    @property
    def principal_uuid(self) -> uuid.UUID:
        return uuid.UUID(self.principal_id)


def _key(session_id: str) -> str:
    return "session:" + hashlib.sha256(session_id.encode()).hexdigest()


class SessionStore:
    def __init__(self, redis: Redis, ttl_seconds: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    async def create(
        self,
        principal_id: uuid.UUID,
        *,
        device_id: uuid.UUID | str | None = None,
        admin: bool = False,
    ) -> tuple[str, SessionData]:
        session_id = secrets.token_urlsafe(32)
        data = SessionData(
            principal_id=str(principal_id),
            csrf_token=secrets.token_urlsafe(32),
            device_id=str(device_id) if device_id else None,
            admin=admin,
        )
        await self._redis.set(_key(session_id), json.dumps(asdict(data)), ex=self._ttl)
        # Index sessions per principal so an admin can sign someone out everywhere.
        await self._redis.sadd(_index(principal_id), _key(session_id))
        await self._redis.expire(_index(principal_id), self._ttl)
        if device_id:
            # ...and per device, so revoking a device ends its sessions too.
            await self._redis.sadd(_device_index(device_id), _key(session_id))
            await self._redis.expire(_device_index(device_id), self._ttl)
        return session_id, data

    async def get(self, session_id: str) -> SessionData | None:
        raw = await self._redis.get(_key(session_id))
        if raw is None:
            return None
        data = json.loads(raw)
        return SessionData(**{k: v for k, v in data.items() if k in _FIELDS})

    async def restore(self, session_id: str, data: SessionData) -> None:
        """Re-create one session (same id and CSRF token) after signing out everywhere else."""
        await self._redis.set(_key(session_id), json.dumps(asdict(data)), ex=self._ttl)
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
