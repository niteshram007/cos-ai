import base64
import os

from sqlalchemy import select

from app import cli
from app.audit.writer import write_audit
from app.auth.token_store import get_cipher
from app.core.crypto import EncryptedBlob, EnvelopeCipher, LocalKeyProvider
from app.db.models import OAuthTokenCache


async def test_rotate_token_keys_reencrypts_old_rows(db, principal, monkeypatch):
    pid = principal.id
    old_key = os.urandom(32)
    monkeypatch.setenv("TOKEN_ENCRYPTION_PREVIOUS_KEYS", f"v0:{base64.b64encode(old_key).decode()}")
    old = EnvelopeCipher(LocalKeyProvider({"v0": old_key}, "v0"))
    context = f"token_cache:{principal.id}"
    blob = old.encrypt(b'{"RefreshToken": {}}', context=context)
    db.add(
        OAuthTokenCache(
            principal_id=principal.id,
            ciphertext=blob.ciphertext,
            wrapped_key=blob.wrapped_key,
            key_version="v0",
        )
    )
    await db.commit()

    stats = await cli.rotate_token_keys()
    assert stats["rotated"] >= 1 and stats["failed"] == 0

    db.expire_all()
    row = await db.scalar(select(OAuthTokenCache).where(OAuthTokenCache.principal_id == pid))
    assert row.key_version == "v1"
    plaintext = get_cipher().decrypt(
        EncryptedBlob(row.ciphertext, row.wrapped_key, row.key_version), context=context
    )
    assert plaintext == b'{"RefreshToken": {}}'

    again = await cli.rotate_token_keys()
    assert again["rotated"] == 0  # already current


async def test_rotate_reports_rows_it_cannot_decrypt(db, principal, monkeypatch):
    monkeypatch.delenv("TOKEN_ENCRYPTION_PREVIOUS_KEYS", raising=False)
    lost = EnvelopeCipher(LocalKeyProvider({"gone": os.urandom(32)}, "gone"))
    blob = lost.encrypt(b"x", context=f"token_cache:{principal.id}")
    db.add(
        OAuthTokenCache(
            principal_id=principal.id,
            ciphertext=blob.ciphertext,
            wrapped_key=blob.wrapped_key,
            key_version="gone",
        )
    )
    await db.commit()
    stats = await cli.rotate_token_keys()
    assert stats["failed"] >= 1
    # Leave the shared test database decryptable for other tests.
    await db.delete(await db.get(OAuthTokenCache, principal.id))
    await db.commit()


async def test_verify_audit_chain(db, principal):
    await write_audit(
        db, action="cli.test", actor_type="system", actor_id="pytest", principal_id=principal.id
    )
    await db.commit()
    count, broken = await cli.verify_audit_chain()
    assert count >= 1 and broken is None


def test_main_generate_kek(capsys):
    assert cli.main(["generate-kek"]) == 0
    assert len(base64.b64decode(capsys.readouterr().out.strip())) == 32


def test_main_verify_audit_chain_exit_code(capsys):
    assert cli.main(["verify-audit-chain"]) == 0
    assert "intact" in capsys.readouterr().out
