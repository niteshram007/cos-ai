"""Password sign-in for servers without (or before) Microsoft sign-in.

Hashes use scrypt from the standard library (N=2^15, r=8, p=1: ~32 MB and ~100 ms per check),
stored as `scrypt$N$r$p$<salt b64>$<hash b64>`. Failed attempts are counted per email in Redis:
after MAX_FAILURES within the window, that email is locked out until the window passes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from redis.asyncio import Redis

MIN_LENGTH = 8
MAX_LENGTH = 128
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
_N, _R, _P, _DKLEN = 2**15, 8, 1, 32
_MAXMEM = 64 * 1024 * 1024

# Checked against when an email has no password, so timing does not reveal which emails exist.
_DUMMY = "scrypt$32768$8$1$AAAAAAAAAAAAAAAAAAAAAA==$" + base64.b64encode(b"\0" * 32).decode()


class WeakPassword(ValueError):
    pass


def check_policy(password: str) -> None:
    if len(password) < MIN_LENGTH:
        raise WeakPassword(f"use at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        raise WeakPassword(f"use at most {MAX_LENGTH} characters")
    if password.strip() != password:
        raise WeakPassword("no spaces at the start or end")
    if len(set(password)) < 4:
        raise WeakPassword("too simple")


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=_MAXMEM)


def hash_password(password: str) -> str:
    check_policy(password)
    salt = secrets.token_bytes(16)
    digest = _derive(password, salt, _N, _R, _P)
    return "$".join(
        ["scrypt", str(_N), str(_R), str(_P), base64.b64encode(salt).decode(),
         base64.b64encode(digest).decode()]
    )  # fmt: skip


def verify_password(password: str, stored: str | None) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = (stored or _DUMMY).split("$")
        if scheme != "scrypt":
            return False
        digest = _derive(password[:MAX_LENGTH], base64.b64decode(salt_b64), int(n), int(r), int(p))
        return hmac.compare_digest(digest, base64.b64decode(hash_b64)) and stored is not None
    except (ValueError, TypeError):
        return False


def _fail_key(email: str) -> str:
    return "pwfail:" + hashlib.sha256(email.encode()).hexdigest()


async def locked_out(redis: Redis, email: str) -> bool:
    count = await redis.get(_fail_key(email))
    return count is not None and int(count) >= MAX_FAILURES


async def record_failure(redis: Redis, email: str) -> None:
    key = _fail_key(email)
    if await redis.incr(key) == 1:
        await redis.expire(key, LOCKOUT_SECONDS)


async def clear_failures(redis: Redis, email: str) -> None:
    await redis.delete(_fail_key(email))
