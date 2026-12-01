"""Password sign-in for servers without (or before) Microsoft sign-in.

Hashes use scrypt from the standard library (N=2^15, r=8, p=1: ~32 MB and ~100 ms per check),
stored as `scrypt$N$r$p$<salt b64>$<hash b64>`. Failed attempts are counted in Redis per
(email, client address) and per email; see `locked_out`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

import anyio
from redis.asyncio import Redis

MIN_LENGTH = 12
MAX_LENGTH = 128
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
_N, _R, _P, _DKLEN = 2**15, 8, 1, 32
_MAXMEM = 64 * 1024 * 1024

# Checked against when an email has no password, so timing does not reveal which emails exist.
_DUMMY = "scrypt$32768$8$1$AAAAAAAAAAAAAAAAAAAAAA==$" + base64.b64encode(b"\0" * 32).decode()


class WeakPassword(ValueError):
    pass


# Bases of the most common leaked passwords; a password that is one of these with digits or
# symbols added (e.g. "Password@2026") is refused. Not a full breach corpus, but it blocks what
# attackers try first.
_COMMON = frozenset(
    """password passw0rd p@ssword p@ssw0rd qwerty qwertyuiop asdfgh asdfghjkl zxcvbnm
    letmein welcome welcome1 admin administrator root changeme default iloveyou monkey dragon
    master sunshine princess football baseball shadow superman batman trustno1 starwars
    hello freedom whatever secret login abc abcdef abcdefg abcdefgh abcd qazwsx qweasd
    india bharat mumbai bangalore bengaluru chennai delhi hyderabad pune mindteck company
    office summer winter spring autumn monday friday january december test testing user
    guest chief staff cosai cos""".split()
)


def _base(password: str) -> str:
    return re.sub(r"[^a-z]", "", password.lower().translate(_LEET))


_LEET = str.maketrans({"@": "a", "4": "a", "3": "e", "1": "i", "!": "i", "0": "o", "$": "s",
                       "5": "s", "7": "t"})  # fmt: skip


def check_policy(password: str, *, email: str | None = None) -> None:
    if len(password) < MIN_LENGTH:
        raise WeakPassword(f"use at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        raise WeakPassword(f"use at most {MAX_LENGTH} characters")
    if password.strip() != password:
        raise WeakPassword("no spaces at the start or end")
    if len(set(password)) < 6:
        raise WeakPassword("too simple; mix more different characters")
    plain = re.sub(r"[^a-z]", "", password.lower())
    base = _base(password)
    for candidate in {plain, base, _base(password.rstrip("0123456789!@#$%^&*._-+=?"))}:
        if candidate in _COMMON or (
            len(candidate) <= 7 and any(candidate.startswith(c) for c in _COMMON)
        ):
            raise WeakPassword("too common; choose something less guessable")
    if re.fullmatch(r"(.+?)\1+", password) or password.isdigit():
        raise WeakPassword("too simple")
    if email:
        local = re.sub(r"[^a-z]", "", email.split("@")[0].lower())
        if len(local) >= 4 and local in base:
            raise WeakPassword("don't use your name or email in the password")


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=_MAXMEM)


def hash_password(password: str, *, email: str | None = None) -> str:
    check_policy(password, email=email)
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


# Throttling is per (account, address), so someone elsewhere cannot lock a person out by
# guessing at their account; a much higher per-account ceiling still stops a distributed attack.
ACCOUNT_CEILING = 50


# scrypt costs ~32 MB and ~100 ms: run it off the event loop, at most two at a time per process,
# so a burst of sign-in attempts cannot exhaust memory or stall other requests.
_SLOTS = 2
_limiter: anyio.CapacityLimiter | None = None


async def check_password(password: str, stored: str | None) -> bool:
    global _limiter
    if _limiter is None:
        _limiter = anyio.CapacityLimiter(_SLOTS)
    return await anyio.to_thread.run_sync(verify_password, password, stored, limiter=_limiter)


async def hash_password_async(password: str, *, email: str | None = None) -> str:
    global _limiter
    if _limiter is None:
        _limiter = anyio.CapacityLimiter(_SLOTS)
    return await anyio.to_thread.run_sync(
        lambda: hash_password(password, email=email), limiter=_limiter
    )


def _fail_key(email: str, ip: str | None) -> str:
    return "pwfail:" + hashlib.sha256(f"{email}|{ip or '-'}".encode()).hexdigest()


def _account_key(email: str) -> str:
    return "pwfail-all:" + hashlib.sha256(email.encode()).hexdigest()


async def locked_out(redis: Redis, email: str, ip: str | None = None) -> bool:
    pair, total = await redis.mget(_fail_key(email, ip), _account_key(email))
    return (pair is not None and int(pair) >= MAX_FAILURES) or (
        total is not None and int(total) >= ACCOUNT_CEILING
    )


async def record_failure(redis: Redis, email: str, ip: str | None = None) -> None:
    for key in (_fail_key(email, ip), _account_key(email)):
        if await redis.incr(key) == 1:
            await redis.expire(key, LOCKOUT_SECONDS)


async def clear_failures(redis: Redis, email: str, ip: str | None = None) -> None:
    await redis.delete(_fail_key(email, ip), _account_key(email))
