"""Two-step verification: time-based one-time codes (RFC 6238, SHA-1, 6 digits, 30 s) from an
authenticator app, plus single-use recovery codes.

- The shared secret (160 random bits) is envelope-encrypted at rest (AES-256-GCM, bound to the
  account's row), so a database dump alone does not reveal it.
- A code is accepted for the current time step and one step either side (clock drift), and only
  if its step is later than the last accepted one, so an observed code cannot be replayed.
- Recovery codes carry 80 random bits each and are stored only as SHA-256 hashes; each works
  once.
- Wrong codes count toward the same per-account lockout as wrong passwords.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import secrets
import struct
import time
from typing import Any
from urllib.parse import quote

from redis.asyncio import Redis
from sqlalchemy import func

from app.db.models import AccessGrant

ISSUER = "COS AI"
DIGITS = 6
PERIOD = 30
WINDOW = 1  # steps either side
RECOVERY_CODES = 10
CHALLENGE_TTL = 300
CHALLENGE_ATTEMPTS = 5
_SETUP_TTL = 600


class MfaError(Exception):
    pass


# --- primitives ---------------------------------------------------------------------------
def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def totp(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD)


def match_step(
    secret: str, code: str, *, after: int | None, now: float | None = None
) -> int | None:
    """The time step `code` belongs to, if it is valid and newer than `after`."""
    code = "".join(ch for ch in code if ch.isdigit())
    if len(code) != DIGITS:
        return None
    step = current_step(now)
    found = None
    for candidate in range(step - WINDOW, step + WINDOW + 1):
        # Compare every candidate (constant work whichever matches).
        if hmac.compare_digest(totp(secret, candidate), code):
            found = candidate
    if found is None or (after is not None and found <= after):
        return None
    return found


def otpauth_uri(secret: str, account: str) -> str:
    label = quote(f"{ISSUER}:{account}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={PERIOD}"
    )


def qr_svg(uri: str) -> str:
    import segno

    buf = io.BytesIO()
    segno.make(uri, error="m").save(buf, kind="svg", scale=5, border=2, dark="#1b1b19")
    return buf.getvalue().decode()


def _normal_recovery(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _hash_recovery(code: str) -> str:
    return hashlib.sha256(_normal_recovery(code).encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], list[str]]:
    """(codes to show once, hashes to store). Each code: 16 base32 characters = 80 bits."""
    codes = []
    for _ in range(RECOVERY_CODES):
        raw = base64.b32encode(secrets.token_bytes(10)).decode()
        codes.append("-".join(raw[i : i + 4] for i in range(0, 16, 4)))
    return codes, [_hash_recovery(c) for c in codes]


# --- account state ------------------------------------------------------------------------
def _context(grant: AccessGrant) -> str:
    return f"mfa_secret:{grant.id}"


def _seal(grant: AccessGrant, secret: str) -> bytes:
    from app.auth.token_store import get_cipher
    from app.core.crypto import pack_blob

    return pack_blob(get_cipher().encrypt(secret.encode(), context=_context(grant)))


def _secret(grant: AccessGrant) -> str | None:
    if not grant.mfa_secret:
        return None
    from app.auth.token_store import get_cipher
    from app.core.crypto import unpack_blob

    return get_cipher().decrypt(unpack_blob(grant.mfa_secret), context=_context(grant)).decode()


def mfa_enabled(grant: AccessGrant | None) -> bool:
    return bool(grant and grant.mfa_secret and grant.mfa_enabled_at)


def mfa_required(settings: Any, role: str | None) -> bool:
    policy = getattr(settings, "mfa_required_for", "admins")
    return policy == "all" or (policy == "admins" and role == "admin")


def enable_mfa(grant: AccessGrant, secret: str, code: str) -> list[str] | None:
    """Turn on with a freshly scanned secret; returns the recovery codes, or None if the code is
    wrong."""
    step = match_step(secret, code, after=None)
    if step is None:
        return None
    codes, hashes = new_recovery_codes()
    grant.mfa_secret = _seal(grant, secret)
    grant.mfa_enabled_at = func.now()
    grant.mfa_last_step = step
    grant.mfa_recovery = hashes
    return codes


def disable_mfa(grant: AccessGrant) -> None:
    grant.mfa_secret = None
    grant.mfa_enabled_at = None
    grant.mfa_last_step = None
    grant.mfa_recovery = None


def regenerate_recovery(grant: AccessGrant) -> list[str]:
    codes, hashes = new_recovery_codes()
    grant.mfa_recovery = hashes
    return codes


def verify_mfa(grant: AccessGrant, code: str) -> str | None:
    """Check an authenticator code or a recovery code; consumes it. Returns "totp", "recovery"
    or None. The caller commits."""
    secret = _secret(grant)
    if secret is None:
        return None
    step = match_step(secret, code, after=grant.mfa_last_step)
    if step is not None:
        grant.mfa_last_step = step
        return "totp"
    if len(_normal_recovery(code)) == 16:
        wanted = _hash_recovery(code)
        remaining = list(grant.mfa_recovery or [])
        for stored in remaining:
            if hmac.compare_digest(stored, wanted):
                remaining.remove(stored)
                grant.mfa_recovery = remaining
                return "recovery"
    return None


def recovery_left(grant: AccessGrant) -> int:
    return len(grant.mfa_recovery or [])


# --- pending sign-ins and set-ups (Redis) -------------------------------------------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_challenge(redis: Redis, email: str, purpose: str = "web") -> str:
    """After a correct password: a short-lived token the second step must present."""
    token = secrets.token_urlsafe(32)
    record = {"email": email, "purpose": purpose, "attempts": 0}
    await redis.set(f"mfa:chal:{_hash(token)}", json.dumps(record), ex=CHALLENGE_TTL)
    return token


async def load_challenge(redis: Redis, token: str) -> dict[str, Any] | None:
    raw = await redis.get(f"mfa:chal:{_hash(token)}") if token else None
    return json.loads(raw) if raw else None


async def fail_challenge(redis: Redis, token: str, record: dict[str, Any]) -> None:
    key = f"mfa:chal:{_hash(token)}"
    record["attempts"] = int(record.get("attempts", 0)) + 1
    if record["attempts"] >= CHALLENGE_ATTEMPTS:
        await redis.delete(key)
    else:
        ttl = await redis.ttl(key)
        await redis.set(key, json.dumps(record), ex=max(int(ttl), 1))


async def end_challenge(redis: Redis, token: str) -> None:
    await redis.delete(f"mfa:chal:{_hash(token)}")


async def start_setup(redis: Redis, principal_id: str) -> str:
    secret = new_secret()
    await redis.set(f"mfa:setup:{principal_id}", secret, ex=_SETUP_TTL)
    return secret


async def pending_setup(redis: Redis, principal_id: str) -> str | None:
    raw = await redis.get(f"mfa:setup:{principal_id}")
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


async def clear_setup(redis: Redis, principal_id: str) -> None:
    await redis.delete(f"mfa:setup:{principal_id}")
