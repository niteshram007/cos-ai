import base64
import os

import pytest

from app.core.crypto import DecryptionError, EncryptedBlob, EnvelopeCipher, LocalKeyProvider


def _cipher(key: bytes = b"a" * 32, version: str = "v1") -> EnvelopeCipher:
    return EnvelopeCipher(LocalKeyProvider({version: key}, version))


def test_round_trip_and_no_plaintext_leak():
    cipher = _cipher()
    secret = b'{"refresh_token": "super-secret-value"}'
    blob = cipher.encrypt(secret, context="token_cache:abc")
    assert b"super-secret-value" not in blob.ciphertext
    assert cipher.decrypt(blob, context="token_cache:abc") == secret


def test_context_is_bound():
    cipher = _cipher()
    blob = cipher.encrypt(b"x", context="token_cache:alice")
    with pytest.raises(DecryptionError):
        cipher.decrypt(blob, context="token_cache:bob")


def test_tampering_detected():
    cipher = _cipher()
    blob = cipher.encrypt(b"payload", context="c")
    flipped = bytearray(blob.ciphertext)
    flipped[-1] ^= 1
    with pytest.raises(DecryptionError):
        cipher.decrypt(
            EncryptedBlob(bytes(flipped), blob.wrapped_key, blob.key_version), context="c"
        )


def test_wrong_kek_fails():
    blob = _cipher(b"a" * 32).encrypt(b"payload", context="c")
    with pytest.raises(DecryptionError):
        _cipher(b"b" * 32).decrypt(blob, context="c")


def test_key_rotation_reads_old_versions():
    old, new = os.urandom(32), os.urandom(32)
    blob = EnvelopeCipher(LocalKeyProvider({"v1": old}, "v1")).encrypt(b"p", context="c")
    rotated = EnvelopeCipher(LocalKeyProvider({"v1": old, "v2": new}, "v2"))
    assert rotated.decrypt(blob, context="c") == b"p"
    assert rotated.encrypt(b"p", context="c").key_version == "v2"


def test_rejects_bad_key():
    with pytest.raises(ValueError):
        LocalKeyProvider.from_b64(base64.b64encode(b"short").decode(), "v1")
