"""Situations: working memory. Live events bound together by what they share. Plain code, no model.

Every pulse:
1. **Live events.** Of the events noticed in the last week, keep those still true now: an overdue
   commitment that is still open, an approval still pending, a task still in the state the event
   reported, a meeting not yet over, important mail not yet handled; anything else for a day.
   Events below FLOOR (device online, task started) never count.
2. **Bind.** Events that share a reference (a person, a name, an organisation, a task, an
   approval, a meeting, a thread) join the same situation, transitively. "Meeting with Ravi at
   14:30" + "you owe Ravi the budget" + "Ravi's unanswered mail" is one situation.
3. **Persist.** Each group is matched to the open situation it overlaps most, so a situation
   keeps its id while it grows; a group matching nothing opens a new one; open situations left
   without live events close.

The reasoner (app.mind.reasoner) thinks about situations rather than single events.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Approval, AwarenessEvent, Commitment, ItemInsight, Situation, Task
from app.taskengine import state as S

FLOOR = 25  # events scoring below this are noticed but never part of a situation
LOOK_BACK = timedelta(days=7)
DEFAULT_LIFE = timedelta(hours=24)
TASK_LIFE = timedelta(hours=48)
MAIL_LIFE = timedelta(days=3)
MEETING_OVER = timedelta(minutes=60)  # a meeting.soon stays live until an hour after it starts
CLOSED_RETENTION = timedelta(days=30)
# References that name a person or an organisation: the ones a situation can be titled after.
ENTITY_PREFIXES = ("person:", "org:", "name:")
TASK_KIND = {
    S.RUNNING: "task.started",
    S.COMPLETED: "task.completed",
    S.FAILED: "task.failed",
    S.PAUSED: "task.paused",
    S.AWAITING_APPROVAL: "task.awaiting_approval",
}


@dataclass
class Bound:
    """One situation in memory: its row and its live events (most important first)."""

    row: Situation
    events: list[AwarenessEvent]
    labels: dict[str, str] = field(default_factory=dict)


def _ref_ids(events: list[AwarenessEvent], prefix: str) -> set[uuid.UUID]:
    out: set[uuid.UUID] = set()
    for e in events:
        for r in e.refs or []:
            if r.startswith(prefix):
                try:
                    out.add(uuid.UUID(r[len(prefix) :]))
                except ValueError:
                    pass
    return out


def _first_id(e: AwarenessEvent, prefix: str) -> uuid.UUID | None:
    for r in e.refs or []:
        if r.startswith(prefix):
            try:
                return uuid.UUID(r[len(prefix) :])
            except ValueError:
                return None
    return None


async def live_events(
    db: AsyncSession, principal_id: uuid.UUID, now: datetime
) -> list[AwarenessEvent]:
    events = list(
        await db.scalars(
            select(AwarenessEvent)
            .where(
                AwarenessEvent.principal_id == principal_id,
                AwarenessEvent.occurred_at >= now - LOOK_BACK,
                AwarenessEvent.salience >= FLOOR,
            )
            .order_by(AwarenessEvent.salience.desc(), AwarenessEvent.id)
        )
    )
    if not events:
        return []
    open_commitments = set()
    if ids := _ref_ids(events, "commitment:"):
        open_commitments = set(
            await db.scalars(
                select(Commitment.id).where(Commitment.id.in_(ids), Commitment.status == "open")
            )
        )
    pending_approvals = set()
    if ids := _ref_ids(events, "approval:"):
        pending_approvals = set(
            await db.scalars(
                select(Approval.id).where(Approval.id.in_(ids), Approval.status == "pending")
            )
        )
    task_kinds: dict[uuid.UUID, str | None] = {}
    if ids := _ref_ids(events, "task:"):
        for tid, state in (
            await db.execute(select(Task.id, Task.state).where(Task.id.in_(ids)))
        ).all():
            task_kinds[tid] = TASK_KIND.get(state)
    unhandled_mail = set()
    if ids := _ref_ids(events, "item:"):
        unhandled_mail = set(
            await db.scalars(
                select(ItemInsight.source_item_id).where(
                    ItemInsight.source_item_id.in_(ids), ItemInsight.handled.is_(False)
                )
            )
        )

    def live(e: AwarenessEvent) -> bool:
        age = now - e.occurred_at
        if e.kind == "commitment.overdue":
            return _first_id(e, "commitment:") in open_commitments
        if e.kind.startswith("approval."):
            return _first_id(e, "approval:") in pending_approvals
        if e.kind.startswith("task."):
            limit = DEFAULT_LIFE if e.kind == "task.completed" else TASK_LIFE
            return age <= limit and task_kinds.get(_first_id(e, "task:")) == e.kind  # type: ignore[arg-type]
        if e.kind == "meeting.soon":
            try:
                starts = datetime.fromisoformat(str(e.data.get("starts_at")))
            except ValueError:
                return age <= DEFAULT_LIFE
            return starts + MEETING_OVER > now
        if e.kind == "mail.important":
            return age <= MAIL_LIFE and _first_id(e, "item:") in unhandled_mail
        return age <= DEFAULT_LIFE

    return [e for e in events if live(e)]


def cluster(events: list[AwarenessEvent]) -> list[list[AwarenessEvent]]:
    """Group events that share any reference, transitively (union-find). Groups come out most
    important first; inside a group, events keep their order (most important first)."""
    parent = list(range(len(events)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, e in enumerate(events):
        for r in e.refs or []:
            if r in owner:
                a, b = find(i), find(owner[r])
                if a != b:
                    parent[max(a, b)] = min(a, b)
            else:
                owner[r] = i
    groups: dict[int, list[AwarenessEvent]] = {}
    for i, e in enumerate(events):
        groups.setdefault(find(i), []).append(e)
    return sorted(groups.values(), key=lambda g: (-max(e.salience for e in g), g[0].id))


def labels_of(events: list[AwarenessEvent]) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in events:
        for k, v in ((e.data or {}).get("labels") or {}).items():
            if v:
                out.setdefault(k, str(v))
    return out


def describe(events: list[AwarenessEvent]) -> tuple[str, int]:
    """(title, salience) for a group: titled after the person or organisation most of its events
    share, else its most important event; salience is the strongest event's, plus a little for
    each further kind of thing involved."""
    labels = labels_of(events)
    counts = Counter(
        r
        for e in events
        for r in set(e.refs or [])
        if r.startswith(ENTITY_PREFIXES) and r in labels
    )
    shared = [r for r, n in counts.most_common() if n >= 2]
    # Prefer a person over a bare name over an organisation when they tie.
    shared.sort(key=lambda r: (-counts[r], ENTITY_PREFIXES.index(r.split(":", 1)[0] + ":")))
    title = labels[shared[0]] if shared else events[0].subject
    kinds = {e.kind for e in events}
    salience = min(100, max(e.salience for e in events) + 5 * (len(kinds) - 1))
    return title[:200] or "Situation", salience


async def bind(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> list[Bound]:
    """Rebuild the person's situations from their live events. The caller flushes/commits."""
    groups = cluster(await live_events(db, principal_id, now))
    open_rows = list(
        await db.scalars(
            select(Situation).where(
                Situation.principal_id == principal_id, Situation.status == "open"
            )
        )
    )
    unused = {r.id: r for r in open_rows}
    out: list[Bound] = []
    for group in groups:
        refs = list(dict.fromkeys(r for e in group for r in e.refs or []))
        ids = [e.id for e in group]
        best: Situation | None = None
        best_overlap = 0
        for row in unused.values():
            overlap = len(set(row.refs or []) & set(refs)) + len(
                set(row.event_ids or []) & set(ids)
            )
            if overlap > best_overlap or (
                overlap == best_overlap and overlap and best and row.opened_at < best.opened_at
            ):
                best, best_overlap = row, overlap
        title, salience = describe(group)
        kinds = sorted({e.kind for e in group})
        if best is not None:
            del unused[best.id]
            row = best
            if (row.event_ids, row.refs, row.title, row.salience) != (ids, refs, title, salience):
                row.updated_at = now
            row.title, row.refs, row.event_ids, row.kinds, row.salience = (
                title,
                refs,
                ids,
                kinds,
                salience,
            )
        else:
            row = Situation(
                id=uuid.uuid4(),
                principal_id=principal_id,
                title=title,
                refs=refs,
                event_ids=ids,
                kinds=kinds,
                salience=salience,
                status="open",
                opened_at=now,
                updated_at=now,
            )
            db.add(row)
        out.append(Bound(row=row, events=group, labels=labels_of(group)))
    for row in unused.values():
        row.status = "closed"
        row.closed_at = now
        row.updated_at = now
        row.focus_rank = None
        row.focused_at = None
    await db.flush()
    return out


def situation_view(row: Situation) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "title": row.title,
        "salience": row.salience,
        "kinds": row.kinds,
        "event_ids": row.event_ids,
        "status": row.status,
        "opened_at": row.opened_at.isoformat() if row.opened_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "focus_rank": row.focus_rank,
        "focus_score": row.focus_score,
        "focused_at": row.focused_at.isoformat() if row.focused_at else None,
        "why": row.why or {},
    }


async def prune(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> None:
    await db.execute(
        delete(Situation).where(
            Situation.principal_id == principal_id,
            Situation.status == "closed",
            Situation.closed_at < now - CLOSED_RETENTION,
        )
    )
