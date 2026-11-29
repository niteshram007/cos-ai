from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.access import client_allowed
from app.auth.sessions import SessionData, SessionStore
from app.auth.token_store import TokenCacheStore, get_cipher
from app.core.config import Settings, get_settings
from app.core.crypto import EnvelopeCipher
from app.core.redis import get_redis
from app.db.session import get_db

SettingsDep = Annotated[Settings, Depends(get_settings)]
DbDep = Annotated[AsyncSession, Depends(get_db)]
RedisDep = Annotated[Redis, Depends(get_redis)]

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def get_session_store(redis: RedisDep, settings: SettingsDep) -> SessionStore:
    return SessionStore(redis, ttl_seconds=settings.session_ttl_hours * 3600)


SessionStoreDep = Annotated[SessionStore, Depends(get_session_store)]


def get_token_store(
    db: DbDep, cipher: Annotated[EnvelopeCipher, Depends(get_cipher)]
) -> TokenCacheStore:
    return TokenCacheStore(db, cipher)


TokenStoreDep = Annotated[TokenCacheStore, Depends(get_token_store)]


async def require_session(
    request: Request, store: SessionStoreDep, settings: SettingsDep
) -> SessionData:
    session_id = request.cookies.get(settings.session_cookie_name)
    session = await store.get(session_id) if session_id else None
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    if not client_allowed(settings, session.device_id, session.admin, request.url.path):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "desktop_app_required")
    if request.method in _UNSAFE_METHODS:
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent, session.csrf_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "csrf_token_invalid")
    return session


CurrentSession = Annotated[SessionData, Depends(require_session)]
