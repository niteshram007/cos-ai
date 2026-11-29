"""Single-use sign-in links, made on the server, for testing before Microsoft sign-in is set up.

Off unless LINK_LOGIN_ENABLED=true. A link is created with `python -m app.cli login-link --email X`
by someone with a shell on the server (who can already read the database), is valid for
10 minutes, works once, and only for an email that would be allowed to sign in anyway (an active
or invited access grant, or a bootstrap admin). Redis stores only a hash of the token.
"""

from __future__ import annotations

import hashlib
import secrets

from redis.asyncio import Redis

from app.auth.access import normalise

LINK_TTL_SECONDS = 600


def _key(token: str) -> str:
    return "loginlink:" + hashlib.sha256(token.encode()).hexdigest()


async def create_login_link(redis: Redis, email: str, ttl: int = LINK_TTL_SECONDS) -> str:
    token = secrets.token_urlsafe(32)
    await redis.set(_key(token), normalise(email), ex=ttl)
    return token


async def consume_login_link(redis: Redis, token: str) -> str | None:
    if not token or len(token) > 128:
        return None
    email = await redis.getdel(_key(token))
    if email is None:
        return None
    return email.decode() if isinstance(email, bytes) else str(email)
