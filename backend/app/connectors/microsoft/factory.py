"""Build Graph clients bound to an app-only or a delegated (principal) token."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.token_store import (
    TokenCacheStore,
    acquire_app_token,
    acquire_delegated_token,
    get_cipher,
)
from app.connectors.microsoft.graph_client import GraphClient
from app.core.config import get_settings


def app_graph_client(*, mailbox_key: str | None = None) -> GraphClient:
    """Application-permission client. Mailbox access must be scoped with Exchange RBAC for
    Applications (see docs/graph-permissions.md); never rely on tenant-wide consent."""
    settings = get_settings()
    return GraphClient(
        acquire_app_token,
        base_url=settings.graph_base_url,
        mailbox_key=mailbox_key,
        max_concurrency=settings.graph_max_concurrency_per_mailbox,
    )


def delegated_graph_client(db: AsyncSession, principal_id: uuid.UUID) -> GraphClient:
    """Client acting as the principal. The caller must commit `db` afterwards so a rotated
    refresh token is persisted."""
    settings = get_settings()
    store = TokenCacheStore(db, get_cipher())

    async def provider() -> str:
        return await acquire_delegated_token(store, principal_id)

    return GraphClient(
        provider,
        base_url=settings.graph_base_url,
        mailbox_key=str(principal_id),
        max_concurrency=settings.graph_max_concurrency_per_mailbox,
    )


def sync_graph_client(db: AsyncSession, principal_id: uuid.UUID) -> GraphClient:
    """Client used by ingestion, per GRAPH_SYNC_AUTH (app-only by default)."""
    if get_settings().graph_sync_auth == "delegated":
        return delegated_graph_client(db, principal_id)
    return app_graph_client(mailbox_key=str(principal_id))
