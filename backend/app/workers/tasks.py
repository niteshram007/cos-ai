"""Celery tasks. Celery workers are synchronous, so each task runs its async body with
`asyncio.run` and opens its own DB session and Redis client (both are bound to an event loop)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, TypeVar

from redis.asyncio import Redis
from sqlalchemy import select

from app.audit.writer import write_audit
from app.connectors.base import registered_connectors
from app.connectors.microsoft.factory import sync_graph_client
from app.connectors.microsoft.subscriptions import (
    create_subscription,
    renew_subscription,
    subscriptions_due,
)
from app.core.config import get_settings
from app.core.metrics import record_items, record_sync
from app.db.models import GraphSubscription, Principal, SyncState
from app.db.session import worker_session
from app.ingestion.embeddings import get_embedder
from app.ingestion.pipeline import embed_pending_chunks
from app.ingestion.service import ensure_subscriptions, run_source_sync
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)
T = TypeVar("T")

TASK_SYNC = "sync.run"
TASK_EMBED = "ingest.embed"
TASK_INTEL_ITEMS = "intel.process_items"
SYNC_COALESCE_SECONDS = 5
SYNC_LOCK_SECONDS = 15 * 60


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@asynccontextmanager
async def worker_redis() -> AsyncIterator[Redis]:
    redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        yield redis
    finally:
        await redis.aclose()


async def on_items_changed(principal_id: uuid.UUID, item_ids: list[uuid.UUID]) -> None:
    """Post-commit hook from the ingestion pipeline: embeddings + intelligence."""
    kwargs = {"principal_id": str(principal_id), "item_ids": [str(i) for i in item_ids]}
    if get_embedder() is not None:
        celery_app.send_task(TASK_EMBED, kwargs=kwargs)
    if get_settings().anthropic_api_key:
        celery_app.send_task(TASK_INTEL_ITEMS, kwargs=kwargs)
    if item_ids:
        # The Today page refreshes when new mail, meetings or chats arrive (2026-12-21).
        from app.realtime.bus import publish_user

        try:
            async with worker_redis() as redis:
                await publish_user(redis, principal_id, "today.changed", {"items": len(item_ids)})
        except Exception:  # noqa: BLE001 - live refresh is best effort
            log.warning("today.changed not published", exc_info=True)


async def request_sync(redis: Redis, principal_id: uuid.UUID | str, source: str) -> bool:
    """Coalesce sync requests: the first request in a window schedules a run after the window,
    so the run observes every change the window absorbed. Returns True if a run was scheduled."""
    if not await redis.set(
        f"syncq:{principal_id}:{source}", "1", nx=True, ex=SYNC_COALESCE_SECONDS
    ):
        return False
    celery_app.send_task(
        TASK_SYNC,
        kwargs={"principal_id": str(principal_id), "source": source},
        countdown=SYNC_COALESCE_SECONDS,
    )
    return True


# --- notifications -----------------------------------------------------------
async def _process_notification(subscription_id: str) -> None:
    async with worker_session() as db, worker_redis() as redis:
        sub = await db.get(GraphSubscription, subscription_id)
        if sub is None:
            log.warning("notification for unknown subscription", extra={"sub": subscription_id})
            return
        sub.last_notification_at = datetime.now(timezone.utc)
        await db.commit()
        await request_sync(redis, sub.principal_id, sub.source)


@celery_app.task(name="graph.process_notification", bind=True, max_retries=5)
def process_notification(
    self: Any, subscription_id: str, change_type: str, resource: str, resource_id: str
) -> None:
    # Notifications only trigger a delta round; the resource itself is never trusted or fetched.
    try:
        run_async(_process_notification(subscription_id))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 10, 600)) from exc


# --- sync --------------------------------------------------------------------
NOT_CONFIGURED = {"skipped": "microsoft 365 not configured"}


def microsoft_ready() -> bool:
    """Every Graph call needs the app registration and a client credential. Without them a sync
    can only fail, and retrying won't help, so sync work is skipped until they are set."""
    settings = get_settings()
    return settings.entra_configured and bool(
        settings.entra_client_secret or settings.entra_client_cert_path
    )


class SyncBusy(Exception):
    pass


async def _sync(principal_id: str, source: str) -> dict[str, Any]:
    if not microsoft_ready():
        return dict(NOT_CONFIGURED)
    async with worker_redis() as redis:
        lock_key = f"synclock:{principal_id}:{source}"
        if not await redis.set(lock_key, "1", nx=True, ex=SYNC_LOCK_SECONDS):
            raise SyncBusy(lock_key)
        try:
            async with worker_session() as db:
                principal = await db.get(Principal, uuid.UUID(principal_id))
                if principal is None:
                    return {"skipped": "unknown principal"}
                try:
                    async with sync_graph_client(db, principal.id) as graph:
                        stats = await run_source_sync(
                            db, graph, principal, source, on_items_changed
                        )
                except Exception:
                    record_sync(source, "error")
                    raise
                record_sync(source, "ok")
                record_items(source, stats.upserted)
                result = vars(stats)
                log.info("sync round complete", extra={"source": source, **result})
                return result
        finally:
            await redis.delete(lock_key)


@celery_app.task(name=TASK_SYNC, bind=True, max_retries=20)
def sync_run(self: Any, principal_id: str, source: str) -> dict[str, Any]:
    try:
        return run_async(_sync(principal_id, source))
    except SyncBusy as exc:
        # Another round is running; run again afterwards so changes after its start are seen.
        raise self.retry(exc=exc, countdown=15) from exc
    except Exception as exc:
        log.exception("sync round failed", extra={"source": source})
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 30, 1800)) from exc


async def _delta_all() -> int:
    if not microsoft_ready():
        return 0
    async with worker_session() as db:
        pairs = (
            await db.execute(select(SyncState.principal_id, SyncState.source).distinct())
        ).all()
    for principal_id, source in pairs:
        celery_app.send_task(
            TASK_SYNC, kwargs={"principal_id": str(principal_id), "source": source}
        )
    return len(pairs)


@celery_app.task(name="sync.delta_all")
def delta_all() -> int:
    return run_async(_delta_all())


async def _connect(principal_id: str) -> dict[str, Any]:
    if not microsoft_ready():
        return dict(NOT_CONFIGURED)
    async with worker_session() as db, worker_redis() as redis:
        principal = await db.get(Principal, uuid.UUID(principal_id))
        if principal is None:
            return {"error": "unknown principal"}
        async with sync_graph_client(db, principal.id) as graph:
            subscriptions = await ensure_subscriptions(db, graph, redis, principal)
        await write_audit(
            db,
            action="sources.connect",
            actor_type="system",
            actor_id="worker",
            principal_id=principal.id,
            details={"subscriptions": subscriptions},
        )
        await db.commit()
    for connector in registered_connectors():
        celery_app.send_task(
            TASK_SYNC, kwargs={"principal_id": principal_id, "source": connector.source}
        )
    return {"subscriptions": subscriptions}


@celery_app.task(name="sources.connect")
def connect_sources(principal_id: str) -> dict[str, Any]:
    return run_async(_connect(principal_id))


# --- embeddings ----------------------------------------------------------------
async def _embed(item_ids: list[str]) -> int:
    embedder = get_embedder()
    if embedder is None:
        return 0
    async with worker_session() as db:
        return await embed_pending_chunks(db, embedder, [uuid.UUID(i) for i in item_ids])


@celery_app.task(name=TASK_EMBED, bind=True, max_retries=8)
def embed(self: Any, principal_id: str, item_ids: list[str]) -> int:
    try:
        return run_async(_embed(item_ids))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 15, 1800)) from exc


# --- lifecycle / maintenance ---------------------------------------------------
async def _recreate(db: Any, graph: Any, redis: Redis, old: GraphSubscription) -> None:
    await create_subscription(
        db,
        graph,
        redis,
        principal_id=old.principal_id,
        source=old.source,
        resource=old.resource,
        change_types=old.change_types,
    )


async def _lifecycle(subscription_id: str, event: str) -> None:
    async with worker_session() as db, worker_redis() as redis:
        sub = await db.get(GraphSubscription, subscription_id)
        if sub is None:
            return
        async with sync_graph_client(db, sub.principal_id) as graph:
            if event == "reauthorizationRequired":
                if not await renew_subscription(db, graph, sub):
                    await _recreate(db, graph, redis, sub)
            elif event == "subscriptionRemoved":
                sub.status = "removed"
                await _recreate(db, graph, redis, sub)
        await write_audit(
            db,
            action=f"graph.lifecycle.{event}",
            actor_type="system",
            actor_id="worker",
            principal_id=sub.principal_id,
            target=subscription_id,
        )
        await db.commit()
        # Any lifecycle event may mean notifications were lost: reconcile with a delta round.
        await request_sync(redis, sub.principal_id, sub.source)


@celery_app.task(name="graph.lifecycle")
def lifecycle(subscription_id: str, event: str) -> None:
    run_async(_lifecycle(subscription_id, event))


async def _renew_subscriptions() -> dict[str, int]:
    renewed = recreated = failed = 0
    async with worker_session() as db, worker_redis() as redis:
        for sub in await subscriptions_due(db, datetime.now(timezone.utc)):
            try:
                async with sync_graph_client(db, sub.principal_id) as graph:
                    if await renew_subscription(db, graph, sub):
                        renewed += 1
                    else:
                        await _recreate(db, graph, redis, sub)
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


async def _channel_subscribe(principal_id: str, team_id: str, channel_id: str) -> str:
    from app.connectors.microsoft.teams import TeamsChannelConnector

    spec = TeamsChannelConnector.channel_subscription(team_id, channel_id)
    async with worker_session() as db, worker_redis() as redis:
        principal = await db.get(Principal, uuid.UUID(principal_id))
        if principal is None:
            return "unknown principal"
        try:
            async with sync_graph_client(db, principal.id) as graph:
                await create_subscription(
                    db,
                    graph,
                    redis,
                    principal_id=principal.id,
                    source="teams_channel",
                    resource=spec.resource,
                    change_types=spec.change_types,
                )
            await db.commit()
            result = "created"
        except Exception as exc:  # webhooks are optional; the reconciler still syncs
            await db.rollback()
            log.warning("channel subscription failed", extra={"err": str(exc)[:200]})
            result = "failed"
    celery_app.send_task(
        TASK_SYNC, kwargs={"principal_id": principal_id, "source": "teams_channel"}
    )
    return result


@celery_app.task(name="sources.channel_subscribe")
def channel_subscribe(principal_id: str, team_id: str, channel_id: str) -> str:
    return run_async(_channel_subscribe(principal_id, team_id, channel_id))


async def _unsubscribe(subscription_ids: list[str]) -> int:
    from app.connectors.microsoft.subscriptions import delete_subscription

    done = 0
    async with worker_session() as db:
        for sub_id in subscription_ids:
            sub = await db.get(GraphSubscription, sub_id)
            if sub is None:
                continue
            try:
                async with sync_graph_client(db, sub.principal_id) as graph:
                    await delete_subscription(db, graph, sub)
                done += 1
            except Exception:
                log.exception("subscription delete failed", extra={"subscription_id": sub_id})
                sub.status = "deleted"
            await db.commit()
    return done


@celery_app.task(name="graph.unsubscribe")
def unsubscribe(subscription_ids: list[str]) -> int:
    return run_async(_unsubscribe(subscription_ids))


# --- intelligence (Phase 3) ----------------------------------------------------
async def _process_items(principal_id: str, item_ids: list[str]) -> dict[str, int]:
    from app.intelligence.extraction import extract_item
    from app.intelligence.llm import LLMRefusal, worker_llm
    from app.intelligence.meetings import meetings_for_transcripts

    ids = [uuid.UUID(i) for i in item_ids]
    extracted = digests = 0
    async with worker_session() as db, worker_llm() as llm:
        principal = await db.get(Principal, uuid.UUID(principal_id))
        if principal is None:
            return {}
        for meeting in await meetings_for_transcripts(db, ids):
            celery_app.send_task(TASK_DIGEST, kwargs={"meeting_id": str(meeting.id)})
            digests += 1
        for item_id in ids:
            try:
                if await extract_item(db, llm, principal, item_id) is not None:
                    extracted += 1
                await db.commit()
            except LLMRefusal:
                await db.rollback()
                log.info("extraction declined by model", extra={"item": str(item_id)})
    return {"extracted": extracted, "digests_queued": digests}


@celery_app.task(name=TASK_INTEL_ITEMS, bind=True, max_retries=5)
def process_items(self: Any, principal_id: str, item_ids: list[str]) -> dict[str, int]:
    try:
        return run_async(_process_items(principal_id, item_ids))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 30, 1800)) from exc


TASK_DIGEST = "intel.digest"
TASK_PREP = "intel.prep"


async def _digest(meeting_id: str) -> bool:
    from app.db.models import Meeting
    from app.intelligence.llm import worker_llm
    from app.intelligence.meetings import generate_digest

    async with worker_session() as db, worker_llm() as llm:
        meeting = await db.get(Meeting, uuid.UUID(meeting_id))
        if meeting is None:
            return False
        principal = await db.get(Principal, meeting.principal_id)
        assert principal is not None
        done = await generate_digest(db, llm, principal, meeting) is not None
        await db.commit()
        if done and meeting.digest:
            from app.db.models import SourceItem
            from app.integrations.webhooks import meeting_payload

            event = await db.get(SourceItem, meeting.calendar_item_id)
            if event is not None:
                await queue_webhooks(
                    db, principal.id, "meeting.notes_ready", meeting_payload(event, meeting.digest)
                )
        return done


@celery_app.task(name=TASK_DIGEST, bind=True, max_retries=5)
def digest(self: Any, meeting_id: str) -> bool:
    try:
        return run_async(_digest(meeting_id))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 60, 1800)) from exc


async def _prep(calendar_item_id: str) -> bool:
    from app.db.models import SourceItem
    from app.intelligence.llm import worker_llm
    from app.intelligence.meetings import generate_prep

    async with worker_session() as db, worker_llm() as llm:
        event = await db.get(SourceItem, uuid.UUID(calendar_item_id))
        if event is None:
            return False
        principal = await db.get(Principal, event.principal_id)
        assert principal is not None
        await generate_prep(db, llm, principal, event)
        await db.commit()
        return True


@celery_app.task(name=TASK_PREP, bind=True, max_retries=3)
def prep(self: Any, calendar_item_id: str) -> bool:
    try:
        return run_async(_prep(calendar_item_id))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=60) from exc


async def _prep_upcoming() -> int:
    from app.intelligence.meetings import meetings_needing_prep

    async with worker_session() as db, worker_redis() as redis:
        events = await meetings_needing_prep(db, datetime.now(timezone.utc))
        queued = 0
        for e in events:
            if await redis.set(f"prepq:{e.id}", "1", nx=True, ex=30 * 60):
                celery_app.send_task(TASK_PREP, kwargs={"calendar_item_id": str(e.id)})
                queued += 1
    return queued


@celery_app.task(name="intel.prep_upcoming")
def prep_upcoming() -> int:
    if not get_settings().anthropic_api_key:
        return 0
    return run_async(_prep_upcoming())


async def _digest_sweep() -> int:
    from app.db.models import Meeting

    async with worker_session() as db:
        ids = list(
            await db.scalars(
                select(Meeting.id).where(
                    Meeting.transcript_status == "available", Meeting.digest.is_(None)
                )
            )
        )
    for mid in ids:
        celery_app.send_task(TASK_DIGEST, kwargs={"meeting_id": str(mid)})
    return len(ids)


@celery_app.task(name="intel.digest_sweep")
def digest_sweep() -> int:
    if not get_settings().anthropic_api_key:
        return 0
    return run_async(_digest_sweep())


async def _daily_briefs() -> int:
    from app.db.models import Brief
    from app.intelligence.brief import (
        REFRESH_EVERY,
        generate_brief,
        is_brief_due,
        is_brief_refresh_due,
    )
    from app.intelligence.llm import worker_llm

    now = datetime.now(timezone.utc)
    generated = 0
    async with worker_session() as db, worker_redis() as redis:
        principals = list(
            await db.scalars(
                select(Principal).where(Principal.id.in_(select(SyncState.principal_id)))
            )
        )
        for principal in principals:
            last = await db.scalar(
                select(Brief)
                .where(Brief.principal_id == principal.id, Brief.kind == "daily")
                .order_by(Brief.brief_date.desc())
                .limit(1)
            )
            morning = is_brief_due(principal, now, last.brief_date if last else None)
            if not morning:
                # The 4-hourly refresh: at most one attempt per 4 hours; an unchanged day
                # reuses the brief with no AI call (generate_brief with redis).
                if not is_brief_refresh_due(principal, now, last):
                    continue
                if not await redis.set(
                    f"briefrefresh:{principal.id}",
                    "1",
                    nx=True,
                    ex=int(REFRESH_EVERY.total_seconds()),
                ):
                    continue
            if not await redis.set(f"brieflock:{principal.id}", "1", nx=True, ex=15 * 60):
                continue
            async with worker_llm() as llm:
                brief = await generate_brief(db, llm, principal, now, redis=redis)
            await db.commit()
            generated += 1
            if morning and (principal.preferences or {}).get("brief_email"):
                await _email_brief(db, principal, brief.content, brief.brief_date)
    return generated


async def _email_brief(db: Any, principal: Principal, content: str, day: Any) -> None:
    """Self-addressed, CEO-enabled delivery: no approval needed, but audited."""
    from app.actions.executor import execute
    from app.connectors.microsoft.factory import delegated_graph_client

    try:
        async with delegated_graph_client(db, principal.id) as graph:
            await execute(
                db,
                graph,
                principal,
                "send_email",
                {
                    "to": [principal.email],
                    "cc": [],
                    "subject": f"Your brief for {day:%A %d %B}",
                    "body": content,
                    "reply_to_id": None,
                },
            )
        await write_audit(
            db,
            action="brief.emailed",
            actor_type="system",
            actor_id="worker",
            principal_id=principal.id,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        log.exception("brief email failed")


@celery_app.task(name="intel.daily_briefs")
def daily_briefs() -> int:
    if not get_settings().anthropic_api_key:
        return 0
    return run_async(_daily_briefs())


# --- actions (Phase 4) -----------------------------------------------------------
async def _expire_approvals() -> int:
    from app.actions.service import expire_stale
    from app.db.models import Approval
    from app.taskengine.service import TaskService

    async with worker_session() as db, worker_redis() as redis:
        due = list(
            await db.scalars(
                select(Approval.id).where(
                    Approval.status == "pending",
                    Approval.expires_at <= datetime.now(timezone.utc),
                    Approval.task_id.is_not(None),
                )
            )
        )
        expired = await expire_stale(db)
        svc = TaskService(db, redis, _worker_enqueue_task)
        for approval_id in due:
            approval = await db.get(Approval, approval_id)
            if approval is not None:
                await svc.on_approval_decided(approval)  # expired plan/step → task rejected
        return expired


@celery_app.task(name="actions.expire_approvals")
def expire_approvals() -> int:
    return run_async(_expire_approvals())


# --- retention (Phase 5) ---------------------------------------------------------
async def _retention() -> dict[str, int]:
    from datetime import timedelta

    from sqlalchemy import delete

    from app.db.models import Conversation, SourceItem

    settings = get_settings()
    now = datetime.now(timezone.utc)
    deleted_items = deleted_convs = 0
    async with worker_session() as db:
        if settings.retention_days > 0:
            result = await db.execute(
                delete(SourceItem).where(
                    SourceItem.occurred_at < now - timedelta(days=settings.retention_days)
                )
            )
            deleted_items = int(result.rowcount or 0)  # type: ignore[attr-defined]
        if settings.conversation_retention_days > 0:
            from app.agent.spend import keep_conversations

            old = Conversation.updated_at < now - timedelta(
                days=settings.conversation_retention_days
            )
            ids = list((await db.scalars(select(Conversation.id).where(old))).all())
            await keep_conversations(db, ids, "chat_retention")
            result = await db.execute(delete(Conversation).where(Conversation.id.in_(ids)))
            deleted_convs = int(result.rowcount or 0)  # type: ignore[attr-defined]
        if deleted_items or deleted_convs:
            await write_audit(
                db,
                action="retention.purge",
                actor_type="system",
                actor_id="worker",
                details={"items": deleted_items, "conversations": deleted_convs},
            )
        await db.commit()
    return {"items": deleted_items, "conversations": deleted_convs}


@celery_app.task(name="maintenance.retention")
def retention() -> dict[str, int]:
    return run_async(_retention())


# --- task engine (Phase 6) -------------------------------------------------------------
async def _worker_enqueue_task(task_id: uuid.UUID, countdown: int = 0) -> None:
    celery_app.send_task("tasks.run", kwargs={"task_id": str(task_id)}, countdown=countdown)


async def _run_task(task_id: str) -> str:
    from app.db.models import Task
    from app.intelligence.llm import LLMError, worker_llm
    from app.taskengine import state as S
    from app.taskengine.runner import run_task
    from app.taskengine.service import TaskService

    async with worker_session() as db, worker_redis() as redis:
        try:
            async with worker_llm() as llm:
                return await run_task(db, redis, llm, uuid.UUID(task_id), _worker_enqueue_task)
        except LLMError as exc:  # e.g. ANTHROPIC_API_KEY missing
            task = await db.get(Task, uuid.UUID(task_id))
            if task is not None and task.state in (S.CREATED, S.PLANNING):
                svc = TaskService(db, redis, None)
                if task.state == S.CREATED:
                    task = await svc.transition(task, S.PLANNING)
                await svc.transition(task, S.FAILED, error=str(exc))
                await svc.commit()
            return "failed"


@celery_app.task(name="tasks.run", bind=True, max_retries=3)
def run_task_job(self: Any, task_id: str) -> str:
    try:
        return run_async(_run_task(task_id))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(2**self.request.retries * 30, 600)) from exc


# --- daily reports (9 AM / 4 PM local) ---------------------------------------------------
async def _reports_due() -> int:
    from app.intelligence.llm import worker_llm
    from app.intelligence.reports import due_principals, due_slot, generate

    now = datetime.now(timezone.utc)
    made = 0
    async with worker_session() as db, worker_redis() as redis:
        for principal in await due_principals(db):
            slot = due_slot(principal, now)
            if slot is None:
                continue
            kind, day = slot
            from app.db.models import Report

            exists = await db.scalar(
                select(Report.id).where(
                    Report.principal_id == principal.id,
                    Report.kind == kind,
                    Report.slot_date == day,
                )
            )
            if exists or not await redis.set(
                f"reportlock:{principal.id}:{kind}:{day}", "1", nx=True, ex=30 * 60
            ):
                continue
            try:
                if get_settings().anthropic_api_key:
                    async with worker_llm() as llm:
                        await generate(
                            db, redis, principal, kind=kind, client=llm, now=now, slot_date=day
                        )
                else:
                    await generate(
                        db, redis, principal, kind=kind, client=None, now=now, slot_date=day
                    )
                made += 1
            except Exception:
                await db.rollback()
                log.exception("daily report failed", extra={"principal_id": str(principal.id)})
    return made


@celery_app.task(name="reports.due")
def reports_due() -> int:
    return run_async(_reports_due())


# --- weekly meetings digest (Friday 17:00 local; master plan phase 4) -------------------
async def _weekly_due() -> int:
    from app.intelligence.llm import worker_llm
    from app.intelligence.reports import due_principals
    from app.intelligence.weekly import generate_weekly, is_due, week_start, zone

    now = datetime.now(timezone.utc)
    made = 0
    async with worker_session() as db, worker_redis() as redis:
        for principal in await due_principals(db):
            if not await is_due(db, principal, now):
                continue
            monday = week_start(now.astimezone(zone(principal)).date())
            if not await redis.set(f"weeklylock:{principal.id}:{monday}", "1", nx=True, ex=60 * 60):
                continue
            try:
                if get_settings().anthropic_api_key:
                    async with worker_llm() as llm:
                        report = await generate_weekly(
                            db, principal, client=llm, now=now, scheduled=True
                        )
                else:
                    report = await generate_weekly(
                        db, principal, client=None, now=now, scheduled=True
                    )
                await queue_webhooks(
                    db,
                    principal.id,
                    "weekly.digest_ready",
                    {"title": report.title, "markdown": report.markdown, "stats": report.stats},
                )
                made += 1
            except Exception:
                await db.rollback()
                log.exception("weekly digest failed", extra={"principal_id": str(principal.id)})
    return made


@celery_app.task(name="reports.weekly_due")
def weekly_due() -> int:
    return run_async(_weekly_due())


# --- follow-through: daily nudges and "looks done?" checks (master plan phase 5) ---------
async def _followthrough() -> dict[str, int]:
    from app.intelligence.followthrough import nudge_commitments, suggest_done
    from app.intelligence.llm import worker_llm
    from app.intelligence.reports import due_principals, zone

    now = datetime.now(timezone.utc)
    nudged = suggested = 0
    async with worker_session() as db, worker_redis() as redis:
        for principal in await due_principals(db):
            try:
                nudged += await nudge_commitments(db, principal, now)  # deduplicated per day
                day = now.astimezone(zone(principal)).date()
                if (
                    get_settings().anthropic_api_key
                    and now.astimezone(zone(principal)).hour >= 8
                    and await redis.set(
                        f"donecheck:{principal.id}:{day}", "1", nx=True, ex=26 * 3600
                    )
                ):
                    async with worker_llm() as llm:
                        suggested += await suggest_done(db, llm, principal, now)
            except Exception:
                await db.rollback()
                log.exception("follow-through failed", extra={"principal_id": str(principal.id)})
    return {"nudged": nudged, "suggested": suggested}


@celery_app.task(name="followthrough.run")
def followthrough() -> dict[str, int]:
    return run_async(_followthrough())


# --- awareness core: sense, attend, think, surface (app.mind) -------------------------------
async def _mind_pulse() -> dict[str, int]:
    from contextlib import AsyncExitStack

    from app.intelligence.llm import worker_llm
    from app.intelligence.reports import due_principals
    from app.mind.loop import pulse
    from app.taskengine.enqueue import celery_enqueue

    settings = get_settings()
    totals = {"people": 0, "noticed": 0, "kept": 0, "thoughts": 0, "alerts": 0}
    if not settings.mind_enabled:
        return totals
    async with AsyncExitStack() as stack:
        db = await stack.enter_async_context(worker_session())
        redis = await stack.enter_async_context(worker_redis())
        # One pulse at a time, even if a slow pulse overlaps the next beat.
        if not await redis.set("mind:pulse:lock", "1", nx=True, ex=settings.mind_pulse_seconds):
            return totals
        client = (
            await stack.enter_async_context(worker_llm()) if settings.anthropic_api_key else None
        )
        for principal in await due_principals(db):
            try:
                stats = await pulse(db, redis, client, principal, enqueue=celery_enqueue)
                await db.commit()
            except Exception:  # noqa: BLE001 - one person's failure must not stop the rest
                log.exception("mind pulse failed", extra={"principal_id": str(principal.id)})
                await db.rollback()
                continue
            totals["people"] += 1
            for k in ("noticed", "kept", "thoughts", "alerts"):
                totals[k] += int(stats.get(k) or 0)
        await redis.delete("mind:pulse:lock")
    return totals


@celery_app.task(name="mind.pulse")
def mind_pulse() -> dict[str, int]:
    return run_async(_mind_pulse())


async def _mind_reflect() -> dict[str, int]:
    """Phase C: the nightly reflection, once per person per day after `mind_reflect_hour`."""
    from contextlib import AsyncExitStack

    from app.intelligence.llm import worker_llm
    from app.intelligence.reports import due_principals
    from app.mind.reflection import reflect_if_due

    settings = get_settings()
    totals = {"people": 0, "reflected": 0, "episodes": 0}
    if not settings.mind_enabled:
        return totals
    async with AsyncExitStack() as stack:
        db = await stack.enter_async_context(worker_session())
        redis = await stack.enter_async_context(worker_redis())
        if not await redis.set("mind:reflect:lock", "1", nx=True, ex=30 * 60):
            return totals
        client = (
            await stack.enter_async_context(worker_llm()) if settings.anthropic_api_key else None
        )
        try:
            for principal in await due_principals(db):
                totals["people"] += 1
                try:
                    result = await reflect_if_due(db, redis, client, principal)
                    await db.commit()
                except Exception:  # noqa: BLE001 - one person's failure must not stop the rest
                    log.exception(
                        "mind reflection failed", extra={"principal_id": str(principal.id)}
                    )
                    await db.rollback()
                    continue
                if result is not None:
                    totals["reflected"] += 1
                    totals["episodes"] += int(result.get("episodes") or 0)
        finally:
            await redis.delete("mind:reflect:lock")
    return totals


@celery_app.task(name="mind.reflect")
def mind_reflect() -> dict[str, int]:
    return run_async(_mind_reflect())


# --- outbound webhooks (master plan phase 5) ------------------------------------------------
TASK_WEBHOOKS = "webhooks.dispatch"


async def queue_webhooks(db: Any, principal_id: uuid.UUID, event: str, data: dict[str, Any]) -> int:
    """One delivery task per subscribed webhook (a slow endpoint only holds up itself)."""
    from app.db.models import Webhook

    if not get_settings().outbound_webhooks_enabled:
        return 0
    ids = list(
        await db.scalars(
            select(Webhook.id).where(
                Webhook.principal_id == principal_id,
                Webhook.disabled_at.is_(None),
                Webhook.events.any(event),  # type: ignore[arg-type]
            )
        )
    )
    for wid in ids:
        celery_app.send_task(
            TASK_WEBHOOKS, kwargs={"webhook_id": str(wid), "event": event, "data": data}
        )
    return len(ids)


async def _dispatch_webhook(webhook_id: str, event: str, data: dict[str, Any]) -> dict[str, Any]:
    from app.db.models import Webhook
    from app.integrations import webhooks

    if not get_settings().outbound_webhooks_enabled:
        return {"skipped": "disabled"}
    async with worker_session() as db:
        hook = await db.get(Webhook, uuid.UUID(webhook_id))
        if (
            hook is None
            or hook.disabled_at is not None
            or not hook.url_sealed
            or event not in hook.events
        ):
            return {"skipped": "gone"}
        url = webhooks.open_url(hook.url_sealed, hook.id)
        secret = webhooks.open_secret(hook.secret, hook.id)
        result = "error"
        for attempt in range(3):
            try:
                code = await asyncio.to_thread(
                    webhooks.deliver, url, hook.format, secret, event, data
                )
                result = str(code)
                if 200 <= code < 300:
                    break
            except webhooks.WebhookError as exc:
                result = str(exc)
            await asyncio.sleep(2**attempt)
        hook.last_sent_at, hook.last_status = datetime.now(timezone.utc), result[:64]
        await db.commit()
        return {"status": result}


@celery_app.task(name=TASK_WEBHOOKS, time_limit=90, soft_time_limit=80)
def dispatch_webhook(webhook_id: str, event: str, data: dict[str, Any]) -> dict[str, Any]:
    return run_async(_dispatch_webhook(webhook_id, event, data))


# --- voice input (awareness core, phase D) --------------------------------------------------
async def _voice_transcribe(job_id: str, audio_b64: str) -> dict[str, Any]:
    import base64

    from app.recordings.voice import RESULT_TTL, encode_result, result_key, transcribe_clip

    try:
        result = await asyncio.to_thread(transcribe_clip, base64.b64decode(audio_b64))
    except Exception as exc:  # noqa: BLE001 - the waiting request gets an error, not a hang
        log.warning("voice clip failed: %s", type(exc).__name__)
        result = {"text": "", "error": "could_not_transcribe"}
    async with worker_redis() as redis:
        key = result_key(job_id)
        await redis.rpush(key, encode_result(result))
        await redis.expire(key, RESULT_TTL)
    return {k: v for k, v in result.items() if k != "text"}  # no spoken words in task results


# A clip nobody waits for any more is not worth transcribing late.
@celery_app.task(name="voice.transcribe", acks_late=False, expires=60, time_limit=120)
def voice_transcribe(job_id: str, audio_b64: str) -> dict[str, Any]:
    return run_async(_voice_transcribe(job_id, audio_b64))


# --- meeting recordings (master plan phase 1) -------------------------------------------
TASK_TRANSCRIBE = "recordings.transcribe"
# Long recordings: "large-v3-turbo" needs ~33 minutes per audio hour on 2 vCPUs, so a 4 h desktop
# recording transcribed all at the end (no live windows, the fallback) takes ~2.2 h; allow 3 h.
# Uploads use the upload model ("small", ~9 minutes per hour: ~36 min for 4 h).
TRANSCRIBE_TIME_LIMIT = 3 * 60 * 60
# acks_late + reject_on_worker_lost redeliver a task whose worker process died (e.g. killed
# for memory), bypassing max_retries. Count deliveries so one bad recording can't block the
# single transcriber forever.
MAX_DELIVERIES = 3


async def _transcribe(recording_id: str, retry: bool) -> dict[str, Any]:
    from app.recordings.service import transcribe

    rid = uuid.UUID(recording_id)
    async with worker_redis() as redis:
        key = f"rec-deliveries:{recording_id}"
        deliveries = int(await redis.incr(key))
        await redis.expire(key, 24 * 60 * 60)
    async with worker_session() as db:
        if deliveries > MAX_DELIVERIES:
            from sqlalchemy import update as sa_update

            from app.db.models import Recording

            await db.execute(
                sa_update(Recording)
                .where(Recording.id == rid, Recording.status.in_(("uploaded", "transcribing")))
                .values(status="failed", error=f"gave up after {MAX_DELIVERIES} attempts")
            )
            await db.commit()
            return {"skipped": "too many attempts"}
        out = await transcribe(db, rid, on_items_changed, retry=retry)
    if out.get("refine"):  # an upload: the accurate pass follows, piece by piece
        await _queue_refine(recording_id)
    return out


@celery_app.task(
    name=TASK_TRANSCRIBE,
    bind=True,
    max_retries=2,
    time_limit=TRANSCRIBE_TIME_LIMIT,
    soft_time_limit=TRANSCRIBE_TIME_LIMIT - 60,
)
def transcribe_recording(self: Any, recording_id: str) -> dict[str, Any]:
    try:
        return run_async(_transcribe(recording_id, retry=self.request.retries > 0))
    except Exception as exc:
        raise self.retry(exc=exc, countdown=300) from exc


TASK_REFINE = "recordings.refine"
# A refine piece in the queue or running marks itself alive this long; the sweep restarts a pass
# that went quiet (a worker died, a piece failed), up to REFINE_RESTARTS times.
REFINE_ALIVE_SECONDS = 60 * 60


async def _queue_refine(recording_id: str) -> None:
    async with worker_redis() as redis:
        await redis.set(f"refine-alive:{recording_id}", "1", ex=REFINE_ALIVE_SECONDS)
    celery_app.send_task(TASK_REFINE, kwargs={"recording_id": recording_id})


async def _refine(recording_id: str) -> dict[str, Any]:
    from app.recordings.service import refine

    async with worker_redis() as redis:
        await redis.set(f"refine-alive:{recording_id}", "1", ex=REFINE_ALIVE_SECONDS)
    async with worker_session() as db:
        out = await refine(db, uuid.UUID(recording_id), on_items_changed)
    if "next" in out:  # to the back of the queue: live calls and new uploads go first
        await _queue_refine(recording_id)
    return out


# One 10-minute piece on the accurate model: ~7 minutes on the transcriber's 1.5 CPUs.
@celery_app.task(name=TASK_REFINE, acks_late=False, time_limit=45 * 60, soft_time_limit=44 * 60)
def refine_recording(recording_id: str) -> dict[str, Any]:
    return run_async(_refine(recording_id))


TASK_TRANSCRIBE_LIVE = "recordings.transcribe_live"


async def _transcribe_live(recording_id: str) -> dict[str, Any]:
    from app.recordings.service import transcribe_live

    async with worker_session() as db:
        return await transcribe_live(db, uuid.UUID(recording_id))


# While a desktop recording runs: queued every ~4 minutes of uploaded audio (see
# service.live_due). Not acknowledged late and never retried: a lost job only means its windows
# wait for the next one or for the final job, and a window that kills the worker isn't retried
# over and over. One 4-minute window is ~2-3 minutes of work; a job that fell behind does several.
@celery_app.task(
    name=TASK_TRANSCRIBE_LIVE, acks_late=False, time_limit=45 * 60, soft_time_limit=44 * 60
)
def transcribe_recording_live(recording_id: str) -> dict[str, Any]:
    return run_async(_transcribe_live(recording_id))


TASK_CATCH_UP = "recordings.catch_up"


async def _catch_up(recording_id: str, job_id: str, minutes: int) -> dict[str, Any]:
    import json

    from app.intelligence.llm import worker_llm
    from app.recordings.service import catch_up

    key = f"catchup:{job_id}"
    async with worker_redis() as redis:
        raw = await redis.get(key)
        if not raw:
            return {"skipped": "expired"}
        owner = json.loads(raw).get("principal_id")
        await redis.set(key, json.dumps({"status": "working", "principal_id": owner}), ex=60 * 60)
        try:
            async with worker_session() as db:
                if get_settings().anthropic_api_key:
                    async with worker_llm() as llm:
                        result = await catch_up(db, uuid.UUID(recording_id), minutes, llm)
                else:
                    result = await catch_up(db, uuid.UUID(recording_id), minutes, None)
        except Exception as exc:
            log.warning("catch-up failed", exc_info=True)
            result = {"status": "failed", "error": type(exc).__name__}
        await redis.delete(f"catchup-active:{recording_id}")
        if await redis.exists(key):  # still wanted (the recording wasn't discarded meanwhile)
            await redis.set(key, json.dumps({**result, "principal_id": owner}), ex=60 * 60)
        return {"status": result.get("status")}


# The desktop asks for 5 minutes (~3 min of work on large-v3-turbo); the API allows up to 15.
@celery_app.task(name=TASK_CATCH_UP, time_limit=15 * 60, soft_time_limit=14 * 60)
def catch_up_recording(recording_id: str, job_id: str, minutes: int) -> dict[str, Any]:
    return run_async(_catch_up(recording_id, job_id, minutes))


async def _recordings_sweep() -> dict[str, int]:
    """Re-queue recordings whose upload finished but whose transcription never started (the
    broker was down) or stalled (a worker died mid-run), once per hour each; close uploads
    that never finished."""
    from datetime import timedelta

    from app.db.models import Recording
    from app.recordings.service import (
        REFINE_RESTARTS,
        STALE_TRANSCRIBING,
        expire_abandoned,
        set_refine_state,
        stalled_refines,
    )

    now = datetime.now(timezone.utc)
    async with worker_session() as db:
        expired = await expire_abandoned(db, now)
        stuck = list(
            await db.scalars(
                select(Recording.id).where(
                    (
                        (Recording.status == "uploaded")
                        & (Recording.updated_at < now - timedelta(minutes=10))
                    )
                    | (
                        (Recording.status == "transcribing")
                        & (Recording.updated_at < now - STALE_TRANSCRIBING)
                    )
                )
            )
        )
        refines = await stalled_refines(db, now)
    queued = restarted = 0
    gave_up: list[uuid.UUID] = []
    async with worker_redis() as redis:
        for rid in stuck:
            if await redis.set(f"rec-sweep:{rid}", "1", nx=True, ex=60 * 60):
                celery_app.send_task(TASK_TRANSCRIBE, kwargs={"recording_id": str(rid)})
                queued += 1
        for rid in refines:
            if await redis.exists(f"refine-alive:{rid}"):
                continue
            tries = int(await redis.incr(f"refine-restarts:{rid}"))
            await redis.expire(f"refine-restarts:{rid}", 8 * 24 * 60 * 60)
            if tries > REFINE_RESTARTS:
                gave_up.append(rid)
                continue
            await _queue_refine(str(rid))
            restarted += 1
    if gave_up:  # the fast transcript stays
        async with worker_session() as db:
            for rid in gave_up:
                rec = await db.get(Recording, rid)
                if rec is not None and rec.transcript_item_id is not None:
                    await set_refine_state(db, rec.transcript_item_id, "failed")
            await db.commit()
    return {"queued": queued, "expired": expired, "refines_restarted": restarted}


@celery_app.task(name="recordings.sweep")
def recordings_sweep() -> dict[str, int]:
    return run_async(_recordings_sweep())


async def _purge_recording_audio() -> int:
    from app.recordings.service import purge_old_audio

    async with worker_session() as db:
        return await purge_old_audio(db)


@celery_app.task(name="recordings.purge_audio")
def purge_recording_audio() -> int:
    return run_async(_purge_recording_audio())


# --- admin console: AI limit alerts and the organisation budget --------------------------------


async def _admin_ids(db: Any) -> list[uuid.UUID]:
    from app.db.models import AccessGrant

    return list(
        await db.scalars(
            select(AccessGrant.principal_id).where(
                AccessGrant.role == "admin",
                AccessGrant.status == "active",
                AccessGrant.principal_id.is_not(None),
            )
        )
    )


async def _allowance_alert(
    principal_id: str, level: int, cap_usd: float, request_id: str | None
) -> int:
    from app.agent.allowance import month_start
    from app.intelligence.notify import notify

    pid = uuid.UUID(principal_id)
    month = f"{month_start(datetime.now(timezone.utc)):%Y%m}"
    sent = 0
    async with worker_session() as db:
        person = await db.get(Principal, pid)
        if person is None:
            return 0
        who = person.display_name or person.email
        if level in (80, 100):
            await notify(
                db,
                pid,
                kind="allowance",
                title=(
                    f"You've used this month's AI allowance (${cap_usd:g})"
                    if level == 100
                    else f"You've used 80% of this month's AI allowance (${cap_usd:g})"
                ),
                body="Chat pauses at the limit until the 1st; you can ask your administrator "
                "for more under AI spend in the side panel."
                if level == 100
                else None,
                link="/app/settings",
                dedupe_key=f"allowance{level}:{month}:{cap_usd:.2f}",
            )
            sent += 1
        if level in (0, 100):
            for admin_id in await _admin_ids(db):
                await notify(
                    db,
                    admin_id,
                    kind="allowance_admin",
                    title=(
                        f"{who} asks for ${cap_usd:g} more AI allowance"
                        if level == 0
                        else f"{who} reached their AI limit (${cap_usd:g})"
                    ),
                    body="Open the admin console to approve, raise the limit or decline."
                    if level == 0
                    else "Raise their limit or add a top-up in the admin console.",
                    link="/app/admin",
                    dedupe_key=f"allowance-admin:{request_id or f'{pid}:{month}:{cap_usd:.2f}'}",
                )
                sent += 1
        await db.commit()
    return sent


@celery_app.task(name="admin.allowance_alert")
def allowance_alert(
    principal_id: str, level: int, cap_usd: float, request_id: str | None = None
) -> int:
    return run_async(_allowance_alert(principal_id, level, cap_usd, request_id))


async def _budget_check() -> dict[str, Any]:
    from app.agent.spend import month_bounds, spend_rows, summarise
    from app.core import org_settings
    from app.intelligence.notify import notify

    async with worker_session() as db:
        budget = float(org_settings.value("ai_org_budget_usd"))
        if budget <= 0:
            return {"budget": 0}
        now = datetime.now(timezone.utc)
        start, end = month_bounds(None, now)
        spent = summarise(await spend_rows(db, start, end))["org_key_cost_usd"]
        level = 100 if spent >= budget else 80 if spent >= 0.8 * budget else 0
        if level:
            for admin_id in await _admin_ids(db):
                await notify(
                    db,
                    admin_id,
                    kind="budget",
                    title=f"AI spend this month: ${spent:.2f}, {level}% of the ${budget:g} budget",
                    body="See Overview in the admin console.",
                    link="/app/admin",
                    dedupe_key=f"budget{level}:{start:%Y%m}:{budget:.2f}",
                )
            await db.commit()
        return {"budget": budget, "spent": round(spent, 2), "level": level}


@celery_app.task(name="admin.budget_check")
def budget_check() -> dict[str, Any]:
    return run_async(_budget_check())
