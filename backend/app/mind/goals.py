"""Goals: what the person is in the middle of, so that what touches it matters more. Plain code.

Standing goals are read fresh every pulse:
- open commitments the person owes, due within a week or already overdue (and overdue ones owed
  to them);
- today's meetings still to come (or started within the hour);
- tasks the assistant is running for them.

Each goal has its own reference ("commitment:<id>", "meeting:<id>", "task:<id>") and the
references of the people and organisations it involves, built the same way the senses build
them (app.mind.senses.People), so an event about Ravi touches "send Ravi the budget".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AwarenessEvent, Commitment, Principal, SourceItem, Task
from app.intelligence.reports import zone
from app.mind.senses import MAX_ATTENDEE_REFS, People, name_ref
from app.taskengine import state as S

DUE_SOON = timedelta(days=7)
MAX_COMMITMENTS = 30
MAX_MEETINGS = 15
MAX_TASKS = 20
MEETING_STARTED = timedelta(hours=1)


@dataclass
class Goal:
    id: str  # its own reference, e.g. "commitment:<uuid>"
    kind: str  # commitment | meeting | task
    label: str
    refs: set[str] = field(default_factory=set)


def _clip(s: str | None, n: int = 70) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


async def standing_goals(db: AsyncSession, principal: Principal, now: datetime) -> list[Goal]:
    tz = zone(principal)
    today = now.astimezone(tz).date()
    people = People(db, principal)
    goals: list[Goal] = []

    for c in await db.scalars(
        select(Commitment)
        .where(
            Commitment.principal_id == principal.id,
            Commitment.status == "open",
            Commitment.due_date.is_not(None),
            Commitment.due_date <= today + DUE_SOON,
        )
        .order_by(Commitment.due_date)
        .limit(MAX_COMMITMENTS)
    ):
        overdue = c.due_date is not None and c.due_date < today
        if c.direction != "i_owe" and not overdue:
            continue
        labels: dict[str, str] = {}
        refs = {f"commitment:{c.id}"}
        person_id = c.counterparty_person_id or await people.resolve_name(c.counterparty_name)
        if person_id:
            await people.load([person_id])
            refs.update(people.refs(person_id, labels))
        if nref := name_ref(c.counterparty_name):
            refs.add(nref)
        verb = "you owe" if c.direction == "i_owe" else "owed to you"
        goals.append(
            Goal(f"commitment:{c.id}", "commitment", f"{_clip(c.description)} ({verb})", refs)
        )

    day_end = datetime.combine(today + timedelta(days=1), time(0), tz)
    for m in await db.scalars(
        select(SourceItem)
        .where(
            SourceItem.principal_id == principal.id,
            SourceItem.source == "calendar",
            SourceItem.is_deleted.is_(False),
            func.coalesce(SourceItem.extra["is_cancelled"].astext, "false") != "true",
            SourceItem.occurred_at > now - MEETING_STARTED,
            SourceItem.occurred_at < day_end,
        )
        .order_by(SourceItem.occurred_at)
        .limit(MAX_MEETINGS)
    ):
        ids = list(m.participant_person_ids or [])
        refs = {f"meeting:{m.id}"}
        if len(ids) <= MAX_ATTENDEE_REFS + 1:
            await people.load(ids)
            labels = {}
            for i in ids:
                refs.update(people.refs(i, labels))
        at = m.occurred_at.astimezone(tz).strftime("%H:%M")
        label = f"{_clip(m.subject or 'Meeting')} at {at}"
        goals.append(Goal(f"meeting:{m.id}", "meeting", label, refs))

    for t in await db.scalars(
        select(Task)
        .where(Task.principal_id == principal.id, Task.state.in_(list(S.ACTIVE)))
        .order_by(Task.updated_at.desc())
        .limit(MAX_TASKS)
    ):
        goals.append(Goal(f"task:{t.id}", "task", _clip(t.title), {f"task:{t.id}"}))
    return goals


def touched(refs: list[str] | set[str], goals: list[Goal], *, itself: bool = True) -> list[Goal]:
    """The goals that share a reference with `refs`. With itself=False a goal does not count as
    touched by the thing it is about (an overdue-commitment event does not "touch" that same
    commitment)."""
    have = set(refs or [])
    return [g for g in goals if (have & g.refs) and (itself or g.id not in have)]


def goal_view(g: Goal) -> dict[str, Any]:
    return {"id": g.id, "kind": g.kind, "label": g.label}


def event_goals(e: AwarenessEvent, goals: list[Goal]) -> list[Goal]:
    return touched(e.refs or [], goals, itself=False)
