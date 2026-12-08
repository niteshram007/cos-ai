"""Personal access tokens: "cos_pat_<43 url-safe chars>". Only the SHA-256 is stored."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.access import _env_allowed, is_bootstrap_admin, normalise
from app.core.config import get_settings
from app.db.models import AccessGrant, ApiToken, Principal

PREFIX = "cos_pat_"
SCOPES = ("read", "transcripts")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


MAX_DAYS = 365


async def create(
    db: AsyncSession, principal_id: uuid.UUID, *, name: str, scopes: list[str], days: int
) -> tuple[ApiToken, str]:
    if not 1 <= days <= MAX_DAYS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"tokens last 1 to {MAX_DAYS} days"
        )
    bad = set(scopes) - set(SCOPES)
    if bad or "read" not in scopes:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "scopes: read, optionally transcripts"
        )
    token = new_token()
    row = ApiToken(
        id=uuid.uuid4(),
        principal_id=principal_id,
        name=name.strip()[:100] or "API token",
        prefix=token[: len(PREFIX) + 4],
        token_hash=_hash(token),
        scopes=sorted(set(scopes)),
        expires_at=datetime.now(timezone.utc) + timedelta(days=days),
    )
    db.add(row)
    await db.flush()
    return row, token


async def _access_ok(db: AsyncSession, principal: Principal) -> bool:
    """The token's owner must still be allowed in: an active access grant (or a configured
    bootstrap/allow-listed address), and not a member restricted to the desktop app."""
    settings = get_settings()
    email = normalise(principal.email)
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == email))
    bootstrap = is_bootstrap_admin(settings, email)
    if grant is not None:
        allowed, admin = grant.status == "active" or bootstrap, grant.role == "admin" or bootstrap
    else:
        allowed, admin = bootstrap or _env_allowed(settings, None, email), bootstrap
    if settings.desktop_only_members and not admin:
        return False
    return allowed


async def revoke_all(db: AsyncSession, principal_id: uuid.UUID) -> int:
    """Revoke every token and disable every webhook of a person (suspension). Caller commits."""
    from app.db.models import Webhook

    now = datetime.now(timezone.utc)
    result = await db.execute(
        update(ApiToken)
        .where(ApiToken.principal_id == principal_id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await db.execute(
        update(Webhook)
        .where(Webhook.principal_id == principal_id, Webhook.disabled_at.is_(None))
        .values(disabled_at=now)
    )
    return int(result.rowcount or 0)


async def authenticate(
    db: AsyncSession, redis: Redis, request: Request, *, scope: str = "read"
) -> tuple[Principal, ApiToken]:
    """Bearer token -> (principal, token). 401 for anything missing, wrong, expired or revoked;
    403 for a missing scope; 429 past the per-token rate limit."""
    settings = get_settings()
    if not settings.api_tokens_enabled:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API tokens are turned off on this server")
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token.startswith(PREFIX):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "a personal API token is required")
    row = await db.scalar(select(ApiToken).where(ApiToken.token_hash == _hash(token)))
    now = datetime.now(timezone.utc)
    if row is None or row.revoked_at is not None or (row.expires_at and row.expires_at <= now):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
    if scope not in row.scopes:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"this token lacks the '{scope}' scope")
    key = f"patrate:{row.id}:{int(now.timestamp() // 60)}"
    count = int(await redis.incr(key))
    if count == 1:
        await redis.expire(key, 120)
    if count > settings.api_token_rate_per_minute:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "rate limit exceeded")
    principal = await db.get(Principal, row.principal_id)
    if principal is None or not await _access_ok(db, principal):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
    if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=5):
        await db.execute(update(ApiToken).where(ApiToken.id == row.id).values(last_used_at=now))
        await db.commit()
    return principal, row
