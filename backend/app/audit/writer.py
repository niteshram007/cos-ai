"""Append-only, hash-chained audit log.

hash_n = HMAC-SHA256(K, hash_{n-1} || canonical_json(record_n)), where K is derived from the
server's key-encryption key: someone with only database access cannot rewrite or forge entries
without breaking the chain. (Rows written before keying used plain SHA-256; verification accepts
those only before the first keyed row.) Writes are serialised with a transaction-scoped advisory
lock so the chain stays linear. The caller commits the surrounding transaction.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import correlation_id
from app.db.models import AuditLog

GENESIS_HASH = "0" * 64
_AUDIT_LOCK_KEY = 0x0A0D17  # arbitrary constant for pg_advisory_xact_lock

ActorType = Literal["user", "agent", "system"]


def _canonical(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str, record: dict[str, Any]) -> str:
    """Unkeyed form (rows from before keying)."""
    return hashlib.sha256((prev_hash + _canonical(record)).encode()).hexdigest()


@lru_cache
def _chain_key() -> bytes | None:
    import base64

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    from app.core.config import get_settings

    kek = get_settings().token_encryption_key
    if not kek:
        return None  # Key Vault-only deployments: no local key material to derive from
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"cos-audit-chain-v1").derive(
        base64.b64decode(kek)
    )


def compute_keyed_hash(prev_hash: str, record: dict[str, Any]) -> str | None:
    key = _chain_key()
    if key is None:
        return None
    return hmac.new(key, (prev_hash + _canonical(record)).encode(), hashlib.sha256).hexdigest()


def _record(row: AuditLog) -> dict[str, Any]:
    return {
        "ts": row.ts.isoformat(),
        "principal_id": str(row.principal_id) if row.principal_id else None,
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "action": row.action,
        "target": row.target,
        "details": row.details,
        "correlation_id": row.correlation_id,
    }


async def write_audit(
    db: AsyncSession,
    *,
    action: str,
    actor_type: ActorType,
    actor_id: str,
    principal_id: uuid.UUID | None = None,
    target: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _AUDIT_LOCK_KEY})
    prev = await db.scalar(select(AuditLog.hash).order_by(AuditLog.id.desc()).limit(1))
    row = AuditLog(
        ts=datetime.now(timezone.utc),
        principal_id=principal_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        target=target,
        details=details or {},
        correlation_id=correlation_id.get(),
        prev_hash=prev or GENESIS_HASH,
    )
    record = _record(row)
    row.hash = compute_keyed_hash(row.prev_hash, record) or compute_hash(row.prev_hash, record)
    db.add(row)
    await db.flush()
    return row


def verify_chain(rows: Iterable[AuditLog]) -> int | None:
    """Return the id of the first row that breaks the chain, or None if intact.
    `rows` must be the full log ordered by id."""
    prev = GENESIS_HASH
    keyed = False
    for row in rows:
        if row.prev_hash != prev:
            return row.id
        record = _record(row)
        if compute_keyed_hash(prev, record) == row.hash:
            keyed = True
        elif keyed or compute_hash(prev, record) != row.hash:
            return row.id
        prev = row.hash
    return None
