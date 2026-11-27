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

    @property
    def principal_uuid(self) -> uuid.UUID:
        return uuid.UUID(self.principal_id)


def _key(session_id: str) -> str:
    return "session:" + hashlib.sha256(session_id.encode()).hexdigest()


class SessionStore:
    def __init__(self, redis: Redis, ttl_seconds: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    async def create(self, principal_id: uuid.UUID) -> tuple[str, SessionData]:
        session_id = secrets.token_urlsafe(32)
        data = SessionData(principal_id=str(principal_id), csrf_token=secrets.token_urlsafe(32))
        await self._redis.set(_key(session_id), json.dumps(asdict(data)), ex=self._ttl)
        return session_id, data

    async def get(self, session_id: str) -> SessionData | None:
        raw = await self._redis.get(_key(session_id))
        if raw is None:
            return None
        return SessionData(**json.loads(raw))

    async def delete(self, session_id: str) -> None:
        await self._redis.delete(_key(session_id))
