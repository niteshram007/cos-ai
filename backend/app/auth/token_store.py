"""Encrypted persistence of per-principal MSAL token caches, and token acquisition."""

from __future__ import annotations

import base64
import logging
import uuid
from functools import lru_cache

import anyio
import msal
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.msal_app import GRAPH_DEFAULT_SCOPE, app_only_msal, build_msal_app
from app.core.config import get_settings
from app.core.crypto import DecryptionError, EncryptedBlob, EnvelopeCipher, LocalKeyProvider
from app.core.keyvault import build_key_provider
from app.db.models import OAuthTokenCache

log = logging.getLogger(__name__)


class ReauthRequired(Exception):
    """The principal's refresh token is missing, expired or revoked: they must sign in again."""


class TokenAcquisitionError(Exception):
    pass


@lru_cache
def get_cipher() -> EnvelopeCipher:
    """Key Vault when configured; otherwise the local KEK plus any previous local keys, so rows
    encrypted before a rotation still decrypt until `python -m app.cli rotate-token-keys`."""
    settings = get_settings()
    if settings.key_vault_url:
        return EnvelopeCipher(build_key_provider(settings))
    if not settings.token_encryption_key:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is not set (run `make keygen`)")
    keys: dict[str, bytes] = {}
    for entry in filter(
        None, (e.strip() for e in settings.token_encryption_previous_keys.split(","))
    ):
        version, _, b64 = entry.partition(":")
        keys[version] = base64.b64decode(b64, validate=True)
    keys[settings.token_encryption_key_version] = base64.b64decode(
        settings.token_encryption_key, validate=True
    )
    return EnvelopeCipher(LocalKeyProvider(keys, settings.token_encryption_key_version))


def _context(principal_id: uuid.UUID) -> str:
    return f"token_cache:{principal_id}"


class TokenCacheStore:
    def __init__(self, db: AsyncSession, cipher: EnvelopeCipher) -> None:
        self._db = db
        self._cipher = cipher

    async def load(self, principal_id: uuid.UUID) -> msal.SerializableTokenCache:
        cache = msal.SerializableTokenCache()
        row = await self._db.scalar(
            select(OAuthTokenCache).where(OAuthTokenCache.principal_id == principal_id)
        )
        if row is not None:
            blob = EncryptedBlob(row.ciphertext, row.wrapped_key, row.key_version)
            try:
                plaintext = self._cipher.decrypt(blob, context=_context(principal_id))
            except DecryptionError:
                # Unknown/retired key: fail closed to "sign in again" rather than crashing.
                log.warning("token cache undecryptable; re-authentication required")
                return cache
            cache.deserialize(plaintext.decode())
        return cache

    async def save(
        self, principal_id: uuid.UUID, cache: msal.SerializableTokenCache, *, force: bool = False
    ) -> None:
        if not (force or cache.has_state_changed):
            return
        blob = self._cipher.encrypt(cache.serialize().encode(), context=_context(principal_id))
        stmt = insert(OAuthTokenCache).values(
            principal_id=principal_id,
            ciphertext=blob.ciphertext,
            wrapped_key=blob.wrapped_key,
            key_version=blob.key_version,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[OAuthTokenCache.principal_id],
            set_={
                "ciphertext": stmt.excluded.ciphertext,
                "wrapped_key": stmt.excluded.wrapped_key,
                "key_version": stmt.excluded.key_version,
            },
        )
        await self._db.execute(stmt)
        cache.has_state_changed = False

    async def delete(self, principal_id: uuid.UUID) -> None:
        row = await self._db.get(OAuthTokenCache, principal_id)
        if row is not None:
            await self._db.delete(row)


async def acquire_delegated_token(
    store: TokenCacheStore, principal_id: uuid.UUID, scopes: list[str] | None = None
) -> str:
    """Silent token for the principal (refreshing if needed). Fails closed with ReauthRequired.

    The caller owns the DB transaction and must commit so a rotated refresh token is persisted.
    """
    scopes = scopes or get_settings().graph_delegated_scopes
    cache = await store.load(principal_id)
    app = build_msal_app(cache=cache)

    def _acquire() -> dict | None:
        accounts = app.get_accounts()
        if not accounts:
            return None
        return app.acquire_token_silent(scopes, account=accounts[0])

    result = await anyio.to_thread.run_sync(_acquire)
    await store.save(principal_id, cache)
    if not result or "access_token" not in result:
        raise ReauthRequired(str((result or {}).get("error", "no_cached_account")))
    return str(result["access_token"])


async def acquire_app_token() -> str:
    def _acquire() -> dict:
        return app_only_msal().acquire_token_for_client(scopes=[GRAPH_DEFAULT_SCOPE])

    result = await anyio.to_thread.run_sync(_acquire)
    if "access_token" not in result:
        raise TokenAcquisitionError(
            f"{result.get('error')}: {result.get('error_description', '')[:200]}"
        )
    return str(result["access_token"])
