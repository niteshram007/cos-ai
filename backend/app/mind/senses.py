"""Senses: notice what changed, with database queries only (no model calls).

Each pulse looks back over a window a little longer than the pulse interval and turns recent
happenings into candidate events. Every event carries a dedupe key, and the table's unique
constraint means each happening is recorded once however many pulses see it. Device presence is
the one thing that has no history in the database: the previous online set is kept in Redis, and
when it is missing (first pulse, Redis restart) the current set becomes the baseline silently.

Each event also carries `refs`, what it is about ("person:<id>", "name:ravi kumar", "org:<id>",
"task:<id>", "approval:<id>", "commitment:<id>", "meeting:<id>", "thread:<id>", ...), and the
display names behind them in `data["labels"]`. Events that share a reference are bound into one
situation (app.mind.situations). The person themselves never becomes a reference (it would tie
every meeting together), nor does their own organisation.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, or_, select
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
    Organization,
    Person,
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
MAX_ATTENDEE_REFS = 12  # a bigger meeting's attendees would tie together unrelated things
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
    refs: list[str] = field(default_factory=list)


def name_ref(name: str | None) -> str | None:
    clean = " ".join((name or "").lower().split())
    return f"name:{clean[:80]}" if clean else None


class People:
    """Who is who, for references: display names, organisations, and which person records are
    the principal themselves (left out)."""

    def __init__(self, db: AsyncSession, principal: Principal) -> None:
        self.db = db
        self.principal = principal
        self.own_email = (principal.email or "").lower()
        self.own_domain = self.own_email.rsplit("@", 1)[-1] if "@" in self.own_email else ""
        self.cache: dict[uuid.UUID, Person | None] = {}
        self.orgs: dict[uuid.UUID, Organization | None] = {}

    async def load(self, ids: list[uuid.UUID]) -> None:
        missing = [i for i in ids if i not in self.cache]
        if not missing:
            return
        for p in await self.db.scalars(select(Person).where(Person.id.in_(missing))):
            self.cache[p.id] = p
        for i in missing:
            self.cache.setdefault(i, None)
        org_ids = [
            p.organization_id
            for p in self.cache.values()
            if p is not None and p.organization_id and p.organization_id not in self.orgs
        ]
        if org_ids:
            for o in await self.db.scalars(
                select(Organization).where(Organization.id.in_(org_ids))
            ):
                self.orgs[o.id] = o
            for i in org_ids:
                self.orgs.setdefault(i, None)

    def is_self(self, p: Person) -> bool:
        return bool(self.own_email) and self.own_email in [e.lower() for e in p.emails or []]

    def refs(
        self, person_id: uuid.UUID | None, labels: dict[str, str], with_org: bool = False
    ) -> list[str]:
        """References for one person (already loaded): their id, name and, optionally, their
        organisation unless it is the principal's own."""
        p = self.cache.get(person_id) if person_id else None
        if p is None or self.is_self(p):
            return []
        out = [f"person:{p.id}"]
        name = p.display_name or (p.emails[0] if p.emails else None)
        if name:
            labels[out[0]] = name
            nref = name_ref(p.display_name)
            if nref:
                out.append(nref)
                labels[nref] = name
        org = self.orgs.get(p.organization_id) if with_org and p.organization_id else None
        if (
            org is not None
            and org.kind != "internal"
            and self.own_domain not in (org.domains or [])
        ):
            out.append(f"org:{org.id}")
            labels[f"org:{org.id}"] = org.name
        return out

    async def resolve_name(self, name: str | None) -> uuid.UUID | None:
        """A person id for a bare name, only when exactly one person matches it."""
        clean = " ".join((name or "").split())
        if len(clean) < 2:
            return None
        rows = list(
            await self.db.scalars(
                select(Person.id)
                .where(
                    Person.principal_id == self.principal.id,
                    or_(
                        func.lower(Person.display_name) == clean.lower(),
                        Person.display_name.ilike(clean.replace("%", "").replace("_", "") + " %"),
                    ),
                )
                .limit(2)
            )
        )
        return rows[0] if len(rows) == 1 else None


async def sense(
    db: AsyncSession, redis: Redis | None, principal: Principal, now: datetime | None = None
) -> list[Seen]:
    now = now or datetime.now(timezone.utc)
    since = now - LOOKBACK
    pid = principal.id
    out: list[Seen] = []
    people = People(db, principal)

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
                {
                    "task_id": str(t.id),
                    "detail": detail,
                    "reason": t.paused_reason,
                    "attempts": t.attempts,
                },
                [f"task:{t.id}"],
            )
        )

    for a in await db.scalars(
        select(Approval).where(Approval.principal_id == pid, Approval.status == "pending")
    ):
        refs = [f"approval:{a.id}"] + ([f"task:{a.task_id}"] if a.task_id else [])
        if a.created_at >= since:
            out.append(
                Seen("approval.new", a.summary[:200], f"approval:{a.id}", {"tool": a.tool}, refs)
            )
        elif now - a.created_at >= APPROVAL_STALE:
            hours = int((now - a.created_at).total_seconds() // 3600)
            out.append(
                Seen(
                    "approval.waiting",
                    a.summary[:200],
                    f"approval_waiting:{a.id}",
                    {"tool": a.tool, "hours": hours},
                    refs,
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
        labels: dict[str, str] = {}
        person_id = c.counterparty_person_id or await people.resolve_name(c.counterparty_name)
        refs = [f"commitment:{c.id}"]
        if person_id:
            await people.load([person_id])
            refs += people.refs(person_id, labels)
        nref = name_ref(c.counterparty_name)
        if nref and nref not in refs:
            refs.append(nref)
            labels[nref] = c.counterparty_name or ""
        out.append(
            Seen(
                "commitment.overdue",
                c.description[:200],
                f"overdue:{c.id}",
                {
                    "direction": c.direction,
                    "who": c.counterparty_name,
                    "due": c.due_date.isoformat() if c.due_date else None,
                    "labels": labels,
                },
                refs,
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
        labels = {}
        refs = [f"meeting:{e.id}"]
        attendees: list[str] = []
        ids = list(e.participant_person_ids or [])
        if e.author_person_id and e.author_person_id not in ids:
            ids.append(e.author_person_id)
        await people.load(ids)
        others = [
            p for i in ids if (p := people.cache.get(i)) is not None and not people.is_self(p)
        ]
        for p in others:
            attendees.append(p.display_name or (p.emails[0] if p.emails else "someone"))
            if len(others) <= MAX_ATTENDEE_REFS:
                refs += people.refs(p.id, labels)
        out.append(
            Seen(
                "meeting.soon",
                (e.subject or "Meeting")[:200],
                f"meeting_soon:{e.id}",
                {
                    "minutes": minutes,
                    "starts_at": e.occurred_at.isoformat(),
                    "attendees": attendees[:20],
                    "labels": labels,
                },
                refs,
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
        labels = {}
        refs = [f"item:{item.id}"] + ([f"thread:{item.thread_id}"[:200]] if item.thread_id else [])
        sender = None
        if item.author_person_id:
            await people.load([item.author_person_id])
            refs += people.refs(item.author_person_id, labels, with_org=True)
            sender = labels.get(f"person:{item.author_person_id}")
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
                    "from": sender,
                    "labels": labels,
                },
                refs,
            )
        )

    for d in await db.scalars(
        select(Document).where(Document.principal_id == pid, Document.created_at >= since)
    ):
        out.append(
            Seen("document.new", d.filename[:200], f"doc:{d.id}", {"kind": d.kind}, [f"doc:{d.id}"])
        )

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
                [f"item:{n.item_id}"] if n.item_id else [],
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
            out.append(
                Seen("device.online", d.name[:200], f"dev:{did}:on:{stamp}", {}, [f"device:{did}"])
            )
        elif did in previous and did not in online:
            out.append(
                Seen(
                    "device.offline", d.name[:200], f"dev:{did}:off:{stamp}", {}, [f"device:{did}"]
                )
            )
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
                "refs": list(dict.fromkeys(r[:200] for r in s.refs)),
            }
        )
    result = await db.execute(
        insert(AwarenessEvent)
        .values(rows)
        .on_conflict_do_nothing(constraint="uq_awareness_events_dedupe")
        .returning(AwarenessEvent.id, AwarenessEvent.kind, AwarenessEvent.subject)
    )
    return [(r.id, r.kind, r.subject) for r in result.all()]
