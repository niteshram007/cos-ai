"""Envelope encryption for secrets at rest (OAuth token caches, later raw payload keys).

Each value is encrypted with a fresh random data-encryption key (DEK) using AES-256-GCM. The DEK
is then wrapped with the key-encryption key (KEK). Only the KEK lives outside the database; in
production `KeyProvider` should be backed by Azure Key Vault (wrap/unwrap) so the KEK never leaves
the HSM.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_LEN = 12


class DecryptionError(Exception):
    pass


@dataclass(frozen=True)
class EncryptedBlob:
    ciphertext: bytes  # nonce || AES-GCM(ciphertext+tag)
    wrapped_key: bytes  # nonce || AES-GCM(DEK) under the KEK
    key_version: str


class KeyProvider(Protocol):
    key_version: str

    def wrap(self, dek: bytes, aad: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes, aad: bytes, key_version: str) -> bytes: ...


class LocalKeyProvider:
    """KEK held in process memory (from settings). Suitable for local dev and as a fallback."""

    def __init__(self, keys: dict[str, bytes], current_version: str) -> None:
        for version, key in keys.items():
            if len(key) != 32:
                raise ValueError(f"KEK {version!r} must be 32 bytes")
        if current_version not in keys:
            raise ValueError("current key version missing from key set")
        self._keys = keys
        self.key_version = current_version

    @classmethod
    def from_b64(cls, b64_key: str, version: str) -> LocalKeyProvider:
        try:
            key = base64.b64decode(b64_key, validate=True)
        except ValueError as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY must be base64") from exc
        return cls({version: key}, version)

    def wrap(self, dek: bytes, aad: bytes) -> bytes:
        nonce = os.urandom(_NONCE_LEN)
        return nonce + AESGCM(self._keys[self.key_version]).encrypt(nonce, dek, aad)

    def unwrap(self, wrapped: bytes, aad: bytes, key_version: str) -> bytes:
        key = self._keys.get(key_version)
        if key is None:
            raise DecryptionError(f"unknown key version {key_version!r}")
        try:
            return AESGCM(key).decrypt(wrapped[:_NONCE_LEN], wrapped[_NONCE_LEN:], aad)
        except Exception as exc:  # cryptography raises InvalidTag
            raise DecryptionError("could not unwrap data key") from exc


class EnvelopeCipher:
    def __init__(self, provider: KeyProvider) -> None:
        self._provider = provider

    def encrypt(self, plaintext: bytes, *, context: str) -> EncryptedBlob:
        """`context` is bound as associated data (e.g. "token_cache:<principal_id>"), so a blob
        copied to another row fails to decrypt."""
        aad = context.encode()
        dek = AESGCM.generate_key(bit_length=256)
        nonce = os.urandom(_NONCE_LEN)
        ciphertext = nonce + AESGCM(dek).encrypt(nonce, plaintext, aad)
        return EncryptedBlob(
            ciphertext=ciphertext,
            wrapped_key=self._provider.wrap(dek, aad),
            key_version=self._provider.key_version,
        )

    def decrypt(self, blob: EncryptedBlob, *, context: str) -> bytes:
        aad = context.encode()
        dek = self._provider.unwrap(blob.wrapped_key, aad, blob.key_version)
        try:
            return AESGCM(dek).decrypt(
                blob.ciphertext[:_NONCE_LEN], blob.ciphertext[_NONCE_LEN:], aad
            )
        except Exception as exc:
            raise DecryptionError("ciphertext failed authentication") from exc


def generate_kek_b64() -> str:
    """Helper for `make keygen`."""
    return base64.b64encode(os.urandom(32)).decode()


def pack_blob(blob: EncryptedBlob) -> bytes:
    """One self-describing byte string:
    u16 len + key version | u16 len + wrapped key | ciphertext."""
    version = blob.key_version.encode()
    return b"".join(
        [
            len(version).to_bytes(2, "big"),
            version,
            len(blob.wrapped_key).to_bytes(2, "big"),
            blob.wrapped_key,
            blob.ciphertext,
        ]
    )


def unpack_blob(raw: bytes) -> EncryptedBlob:
    try:
        vlen = int.from_bytes(raw[0:2], "big")
        version = raw[2 : 2 + vlen].decode()
        pos = 2 + vlen
        wlen = int.from_bytes(raw[pos : pos + 2], "big")
        wrapped = raw[pos + 2 : pos + 2 + wlen]
        ciphertext = raw[pos + 2 + wlen :]
    except (UnicodeDecodeError, IndexError) as exc:
        raise DecryptionError("malformed encrypted value") from exc
    if not wrapped or len(ciphertext) < _NONCE_LEN + 16:
        raise DecryptionError("malformed encrypted value")
    return EncryptedBlob(ciphertext=ciphertext, wrapped_key=wrapped, key_version=version)
