"""Celery tasks. Celery workers are synchronous, so each task runs its async body with
`asyncio.run` and opens its own DB session (see app.db.session.worker_session)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from datetime import datetime, timezone
from typing import Any, TypeVar

from sqlalchemy import select

from app.audit.writer import write_audit
from app.connectors.base import get_connector, registered_connectors
from app.connectors.microsoft.factory import app_graph_client
from app.connectors.microsoft.subscriptions import (
    create_subscription,
    renew_subscription,
    subscriptions_due,
)
from app.core.redis import get_redis
from app.db.models import GraphSubscription, Principal, SyncState
from app.db.session import worker_session
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)
T = TypeVar("T")


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# --- notifications -----------------------------------------------------------
async def _process_notification(
    subscription_id: str, change_type: str, resource: str, resource_id: str
) -> None:
    async with worker_session() as db:
        sub = await db.get(GraphSubscription, subscription_id)
        if sub is None:
            log.warning("notification for unknown subscription", extra={"sub": subscription_id})
            return
        sub.last_notification_at = datetime.now(timezone.utc)
        connector = get_connector(sub.source)
        if connector is None:
            log.info("no connector registered yet", extra={"source": sub.source})
            await db.commit()
            return
        principal = await db.get(Principal, sub.principal_id)
        if principal is None:
            return
        items = await connector.handle_notification(db, principal, sub, change_type, resource)
        # Phase 1: persist items via app.ingestion (normalise → resolve → chunk → embed).
        log.info("notification processed", extra={"source": sub.source, "items": len(items)})
        await db.commit()


@celery_app.task(name="graph.process_notification", bind=True, max_retries=5)
def process_notification(
    self: Any, subscription_id: str, change_type: str, resource: str, resource_id: str
) -> None:
    try:
        run_async(_process_notification(subscription_id, change_type, resource, resource_id))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 10, 600)) from exc


# --- lifecycle ---------------------------------------------------------------
async def _lifecycle(subscription_id: str, event: str) -> None:
    async with worker_session() as db:
        sub = await db.get(GraphSubscription, subscription_id)
        if sub is None:
            return
        async with app_graph_client(mailbox_key=str(sub.principal_id)) as graph:
            if event == "reauthorizationRequired":
                if not await renew_subscription(db, graph, sub):
                    await _recreate(db, graph, sub)
            elif event == "subscriptionRemoved":
                sub.status = "removed"
                await _recreate(db, graph, sub)
            # Every lifecycle event may mean notifications were lost: reconcile with delta sync.
        await write_audit(
            db,
            action=f"graph.lifecycle.{event}",
            actor_type="system",
            actor_id="worker",
            principal_id=sub.principal_id,
            target=subscription_id,
        )
        await db.commit()
    celery_app.send_task("sync.delta_all")


async def _recreate(db: Any, graph: Any, old: GraphSubscription) -> None:
    await create_subscription(
        db,
        graph,
        get_redis(),
        principal_id=old.principal_id,
        source=old.source,
        resource=old.resource,
        change_types=old.change_types,
    )


@celery_app.task(name="graph.lifecycle")
def lifecycle(subscription_id: str, event: str) -> None:
    run_async(_lifecycle(subscription_id, event))


# --- maintenance -------------------------------------------------------------
async def _renew_subscriptions() -> dict[str, int]:
    renewed = recreated = failed = 0
    async with worker_session() as db:
        for sub in await subscriptions_due(db, datetime.now(timezone.utc)):
            try:
                async with app_graph_client(mailbox_key=str(sub.principal_id)) as graph:
                    if await renew_subscription(db, graph, sub):
                        renewed += 1
                    else:
                        await _recreate(db, graph, sub)
                        recreated += 1
                await db.commit()
            except Exception:
                failed += 1
                await db.rollback()
                log.exception("subscription renewal failed", extra={"subscription_id": sub.id})
    stats = {"renewed": renewed, "recreated": recreated, "failed": failed}
    log.info("subscription renewal run", extra=stats)
    return stats


@celery_app.task(name="graph.renew_subscriptions")
def renew_subscriptions() -> dict[str, int]:
    return run_async(_renew_subscriptions())


async def _delta_all() -> int:
    connectors = registered_connectors()
    if not connectors:
        return 0
    runs = 0
    async with worker_session() as db:
        states = (await db.scalars(select(SyncState))).all()
        for state in states:
            connector = get_connector(state.source)
            principal = await db.get(Principal, state.principal_id)
            if connector is None or principal is None:
                continue
            try:
                result = await connector.delta_sync(db, principal, state)
                state.delta_link = result.delta_link or state.delta_link
                state.last_synced_at = datetime.now(timezone.utc)
                state.last_error = None
                runs += 1
            except Exception as exc:
                state.last_error = str(exc)[:1000]
                log.exception("delta sync failed", extra={"source": state.source})
            await db.commit()
    return runs


@celery_app.task(name="sync.delta_all")
def delta_all() -> int:
    return run_async(_delta_all())
