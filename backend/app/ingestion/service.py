"""Orchestration used by workers and the API: connect sources, run sync rounds."""

from __future__ import annotations

import logging
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.connectors.microsoft  # noqa: F401  (registers connectors)
from app.connectors.base import SyncContext, SyncStats, get_connector, registered_connectors
from app.connectors.microsoft.graph_client import GraphClient, GraphError
from app.connectors.microsoft.subscriptions import create_subscription
from app.core.config import get_settings
from app.db.models import GraphSubscription, Principal, SyncState
from app.ingestion.pipeline import EmbedEnqueue, IngestionPipeline

log = logging.getLogger(__name__)


def make_pipeline(
    db: AsyncSession, principal: Principal, enqueue_embedding: EmbedEnqueue | None
) -> IngestionPipeline:
    return IngestionPipeline(
        db,
        principal,
        internal_domains=get_settings().internal_domains,
        enqueue_embedding=enqueue_embedding,
    )


async def ensure_subscriptions(
    db: AsyncSession, graph: GraphClient, redis: Redis, principal: Principal
) -> dict[str, Any]:
    """Create change-notification subscriptions that are missing. Failure is not fatal: the
    delta reconciler still keeps data fresh, only real-time updates are lost."""
    result: dict[str, Any] = {}
    if not get_settings().graph_webhooks_enabled:
        return {"webhooks": "disabled"}
    for connector in registered_connectors():
        for spec in connector.subscription_specs(principal):
            existing = await db.scalar(
                select(GraphSubscription).where(
                    GraphSubscription.principal_id == principal.id,
                    GraphSubscription.resource == spec.resource,
                    GraphSubscription.status == "active",
                )
            )
            if existing is not None:
                result[connector.source] = "active"
                continue
            try:
                await create_subscription(
                    db,
                    graph,
                    redis,
                    principal_id=principal.id,
                    source=connector.source,
                    resource=spec.resource,
                    change_types=spec.change_types,
                )
                await db.commit()
                result[connector.source] = "created"
            except GraphError as exc:
                await db.rollback()
                log.warning(
                    "subscription create failed",
                    extra={"source": connector.source, "status": exc.status, "code": exc.code},
                )
                result[connector.source] = f"failed: {exc.code}"
    return result


async def run_source_sync(
    db: AsyncSession,
    graph: GraphClient,
    principal: Principal,
    source: str,
    enqueue_embedding: EmbedEnqueue | None,
) -> SyncStats:
    connector = get_connector(source)
    if connector is None:
        raise ValueError(f"no connector for source {source!r}")
    ctx = SyncContext(
        db=db,
        graph=graph,
        principal=principal,
        pipeline=make_pipeline(db, principal, enqueue_embedding),
    )
    total = SyncStats()
    for state in await connector.ensure_sync_states(ctx):
        state_id = state.id
        try:
            total.add(await connector.sync(ctx, state))
        except Exception as exc:
            await db.rollback()
            fresh = await db.get(SyncState, state_id)
            if fresh is not None:
                fresh.last_error = f"{type(exc).__name__}: {exc}"[:1000]
                await db.commit()
            raise
    return total
