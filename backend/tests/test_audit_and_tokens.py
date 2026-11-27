import msal
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.audit.writer import verify_chain, write_audit
from app.auth.token_store import TokenCacheStore, get_cipher
from app.db.models import AuditLog, OAuthTokenCache


async def test_audit_chain_is_linked_and_verifiable(db, principal):
    for i in range(3):
        await write_audit(
            db,
            action="test.event",
            actor_type="system",
            actor_id="pytest",
            principal_id=principal.id,
            details={"i": i},
        )
    await db.commit()
    rows = (await db.scalars(select(AuditLog).order_by(AuditLog.id))).all()
    assert verify_chain(rows) is None
    assert rows[-1].prev_hash == rows[-2].hash

    rows[-2].details = {"i": "tampered"}  # in-memory tamper (DB forbids real updates)
    assert verify_chain(rows) == rows[-2].id
    await db.rollback()


async def test_audit_log_rejects_update_and_delete(db, principal):
    await write_audit(
        db, action="x", actor_type="system", actor_id="pytest", principal_id=principal.id
    )
    await db.commit()
    with pytest.raises(DBAPIError, match="append-only"):
        await db.execute(text("UPDATE audit_log SET action = 'y'"))
    await db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        await db.execute(text("DELETE FROM audit_log"))
    await db.rollback()


async def test_token_cache_encrypted_round_trip(db, principal):
    store = TokenCacheStore(db, get_cipher())
    cache = msal.SerializableTokenCache()
    cache.deserialize('{"RefreshToken": {"k": {"secret": "refresh-token-value"}}}')
    await store.save(principal.id, cache, force=True)
    await db.commit()

    row = await db.get(OAuthTokenCache, principal.id)
    assert b"refresh-token-value" not in row.ciphertext

    loaded = await TokenCacheStore(db, get_cipher()).load(principal.id)
    assert "refresh-token-value" in loaded.serialize()
