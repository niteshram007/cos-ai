"""Senses: notice what changed, with database queries only (no model calls).

Each pulse looks back over a window a little longer than the pulse interval and turns recent
happenings into candidate events. Every event carries a dedupe key, and the table's unique
constraint means each happening is recorded once however many pulses see it. Device presence is
the one thing that has no history in the database: the previous online set is kept in Redis, and
when it is missing (first pulse, Redis restart) the current set becomes the baseline silently.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Approval,
    AwarenessEvent,
    Commitment,
    Device,
    Document,
    ItemInsight,
    Notification,
    Principal,
    SourceItem,
    Task,
)
from app.mind.attention import score
from app.realtime.bus import is_online
from app.taskengine import state as S

LOOKBACK = timedelta(minutes=20)  # > pulse interval, so a late pulse misses nothing
MEETING_AHEAD = timedelta(minutes=60)
APPROVAL_STALE = timedelta(hours=2)
# Notifications that duplicate what the task and approval senses already notice.
COVERED_NOTIFICATIONS = {"task_completed", "task_failed", "approval", "mind", "promise"}
TASK_STATES = {
    S.RUNNING: "task.started",
    S.COMPLETED: "task.completed",
    S.FAILED: "task.failed",
    S.PAUSED: "task.paused",
    S.AWAITING_APPROVAL: "task.awaiting_approval",
}


@dataclass
class Seen:
    kind: str
    subject: str
    dedupe_key: str
    data: dict[str, Any] = field(default_factory=dict)


async def sense(
    db: AsyncSession, redis: Redis | None, principal: Principal, now: datetime | None = None
) -> list[Seen]:
    now = now or datetime.now(timezone.utc)
    since = now - LOOKBACK
    pid = principal.id
    out: list[Seen] = []

    for t in await db.scalars(
        select(Task).where(Task.principal_id == pid, Task.updated_at >= since)
    ):
        kind = TASK_STATES.get(t.state)
        if kind is None:
            continue
        detail = ((t.result or {}).get("summary") or t.error or t.paused_reason or "")[:300]
        out.append(
            Seen(
                kind,
                t.title[:200],
                f"task:{t.id}:{t.state}:{t.attempts}",
                {"task_id": str(t.id), "detail": detail, "reason": t.paused_reason},
            )
        )

    for a in await db.scalars(
        select(Approval).where(Approval.principal_id == pid, Approval.status == "pending")
    ):
        if a.created_at >= since:
            out.append(Seen("approval.new", a.summary[:200], f"approval:{a.id}", {"tool": a.tool}))
        elif now - a.created_at >= APPROVAL_STALE:
            hours = int((now - a.created_at).total_seconds() // 3600)
            out.append(
                Seen(
                    "approval.waiting",
                    a.summary[:200],
                    f"approval_waiting:{a.id}",
                    {"tool": a.tool, "hours": hours},
                )
            )

    today = now.date()
    for c in await db.scalars(
        select(Commitment).where(
            Commitment.principal_id == pid,
            Commitment.status == "open",
            Commitment.due_date.is_not(None),
            Commitment.due_date < today,
        )
    ):
        out.append(
            Seen(
                "commitment.overdue",
                c.description[:200],
                f"overdue:{c.id}",
                {
                    "direction": c.direction,
                    "who": c.counterparty_name,
                    "due": c.due_date.isoformat() if c.due_date else None,
                },
            )
        )

    for e in await db.scalars(
        select(SourceItem).where(
            SourceItem.principal_id == pid,
            SourceItem.source == "calendar",
            SourceItem.is_deleted.is_(False),
            SourceItem.occurred_at > now,
            SourceItem.occurred_at <= now + MEETING_AHEAD,
        )
    ):
        minutes = int((e.occurred_at - now).total_seconds() // 60)
        out.append(
            Seen(
                "meeting.soon",
                (e.subject or "Meeting")[:200],
                f"meeting_soon:{e.id}",
                {"minutes": minutes, "starts_at": e.occurred_at.isoformat()},
            )
        )

    rows = await db.execute(
        select(ItemInsight, SourceItem)
        .join(SourceItem, SourceItem.id == ItemInsight.source_item_id)
        .where(
            ItemInsight.principal_id == pid,
            ItemInsight.created_at >= since,
            ItemInsight.handled.is_(False),
            SourceItem.source == "mail",
        )
    )
    for insight, item in rows.all():
        if insight.priority != "high" and insight.score < 60 and not insight.needs_reply:
            continue
        out.append(
            Seen(
                "mail.important",
                (item.subject or "(no subject)")[:200],
                f"mail:{item.id}",
                {
                    "score": insight.score,
                    "priority": insight.priority,
                    "needs_reply": insight.needs_reply,
                    "risk_flags": list(insight.risk_flags or []),
                    "summary": (insight.summary or "")[:300],
                },
            )
        )

    for d in await db.scalars(
        select(Document).where(Document.principal_id == pid, Document.created_at >= since)
    ):
        out.append(Seen("document.new", d.filename[:200], f"doc:{d.id}", {"kind": d.kind}))

    for n in await db.scalars(
        select(Notification).where(
            Notification.principal_id == pid, Notification.created_at >= since
        )
    ):
        if n.kind in COVERED_NOTIFICATIONS:
            continue
        out.append(
            Seen(
                f"notice.{n.kind}"[:48],
                n.title[:200],
                f"notif:{n.id}",
                {"body": (n.body or "")[:300]},
            )
        )

    if redis is not None:
        out.extend(await _devices(db, redis, pid, now))
    return out


async def _devices(db: AsyncSession, redis: Redis, pid: uuid.UUID, now: datetime) -> list[Seen]:
    devices = list(
        await db.scalars(
            select(Device).where(Device.principal_id == pid, Device.status == "active")
        )
    )
    online = {str(d.id) for d in devices if await is_online(redis, d.id)}
    key = f"mind:online:{pid}"
    previous_raw = await redis.get(key)
    await redis.set(key, json.dumps(sorted(online)), ex=7 * 24 * 3600)
    if previous_raw is None:
        return []  # baseline
    previous = set(json.loads(previous_raw))
    stamp = now.strftime("%Y%m%d%H%M")
    out = []
    for d in devices:
        did = str(d.id)
        if did in online and did not in previous:
            out.append(Seen("device.online", d.name[:200], f"dev:{did}:on:{stamp}"))
        elif did in previous and did not in online:
            out.append(Seen("device.offline", d.name[:200], f"dev:{did}:off:{stamp}"))
    return out


async def record(
    db: AsyncSession, principal_id: uuid.UUID, seen: list[Seen], now: datetime | None = None
) -> list[tuple[int, str, str]]:
    """Store new events with their attention score; already-recorded ones are skipped.
    Returns (id, kind, subject) of the ones that are new."""
    if not seen:
        return []
    now = now or datetime.now(timezone.utc)
    rows = []
    for s in seen:
        salience, reasons = score(s.kind, s.data)
        rows.append(
            {
                "principal_id": principal_id,
                "kind": s.kind,
                "subject": s.subject,
                "data": s.data,
                "salience": salience,
                "reasons": reasons,
                "dedupe_key": s.dedupe_key[:200],
                "occurred_at": now,
            }
        )
    result = await db.execute(
        insert(AwarenessEvent)
        .values(rows)
        .on_conflict_do_nothing(constraint="uq_awareness_events_dedupe")
        .returning(AwarenessEvent.id, AwarenessEvent.kind, AwarenessEvent.subject)
    )
    return [(r.id, r.kind, r.subject) for r in result.all()]
