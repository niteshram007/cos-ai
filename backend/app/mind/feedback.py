"""Feedback: what became of each thought, and how useful each rule has been. Plain code.

**Outcomes** (settled every pulse, kept on the thought):
- dismissed: the person dismissed it (set at once by app.mind.loop.dismiss);
- acted: within ACT_WINDOW, something it was about was dealt with: the commitment closed, the
  approval decided, the stuck or failed task moved on, the mail handled;
- opened: its alert was opened (the notification was read), with nothing else done;
- ignored: a day went by with none of the above;
- merged: the model folded it into a combined thought (app.mind.loop); not counted.

**Usefulness** per rule (and "model" for the model's own thoughts) over the last 30 days:

    score = (acted x 1 + opened x 0.5 - ignored x 0.2 - dismissed x 1) / notes

Once a rule has MIN_NOTES settled notes its score moves its future notes' importance by up to
+10 / -15 (`adjustment`), and a score of MUTE_BELOW or less stops it alerting. Scores are kept
in `mind_beliefs` (kind "rule") for the "why" view. Rules the nightly reflection marked quiet
(app.mind.reflection) keep that treatment instead; the two never stack.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Approval,
    AwarenessEvent,
    Commitment,
    ItemInsight,
    MindBelief,
    Notification,
    Task,
    Thought,
)
from app.mind.beliefs import put_belief
from app.mind.situations import TASK_KIND

ACT_WINDOW = timedelta(hours=24)
SETTLE_LOOK_BACK = timedelta(days=3)
WINDOW = timedelta(days=30)
MIN_NOTES = 3
MUTE_BELOW = -0.4
WEIGHTS = {"acted": 1.0, "opened": 0.5, "ignored": -0.2, "dismissed": -1.0}
MAX_SETTLE = 300


def _uuid(ref: str, prefix: str) -> uuid.UUID | None:
    if not ref.startswith(prefix):
        return None
    try:
        return uuid.UUID(ref[len(prefix) :])
    except ValueError:
        return None


async def _acted(db: AsyncSession, t: Thought, events: list[AwarenessEvent]) -> bool:
    """Was something this thought was about dealt with after it was thought?"""
    since = t.created_at
    until = since + ACT_WINDOW
    for e in events:
        refs = e.refs or []
        if e.kind == "commitment.overdue":
            for r in refs:
                if (cid := _uuid(r, "commitment:")) is not None:
                    c = await db.get(Commitment, cid)
                    if (
                        c is not None
                        and c.status != "open"
                        and (c.completed_at is None or since <= c.completed_at <= until)
                    ):
                        return True
        elif e.kind.startswith("approval.") or e.kind == "task.awaiting_approval":
            for r in refs:
                if (aid := _uuid(r, "approval:")) is not None:
                    a = await db.get(Approval, aid)
                    decided = a.decided_at if a is not None else None
                    if decided is not None and since <= decided <= until:
                        return True
        if e.kind in ("task.failed", "task.paused", "task.awaiting_approval"):
            for r in refs:
                if (tid := _uuid(r, "task:")) is not None:
                    task = await db.get(Task, tid)
                    if (
                        task is not None
                        and TASK_KIND.get(task.state) != e.kind
                        and since <= task.updated_at <= until
                    ):
                        return True
        elif e.kind == "mail.important":
            for r in refs:
                if (iid := _uuid(r, "item:")) is not None:
                    ins = await db.scalar(
                        select(ItemInsight).where(ItemInsight.source_item_id == iid)
                    )
                    if ins is not None and ins.handled and since <= ins.updated_at <= until:
                        return True
    return False


async def settle(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> int:
    """Decide the outcome of recent thoughts that have none yet. Returns how many were settled."""
    open_thoughts = list(
        await db.scalars(
            select(Thought)
            .where(
                Thought.principal_id == principal_id,
                Thought.outcome.is_(None),
                Thought.created_at >= now - SETTLE_LOOK_BACK,
                Thought.created_at < now,
            )
            .order_by(Thought.created_at)
            .limit(MAX_SETTLE)
        )
    )
    if not open_thoughts:
        return 0
    ids = {i for t in open_thoughts for i in t.event_ids or []}
    events = (
        {
            e.id: e
            for e in await db.scalars(select(AwarenessEvent).where(AwarenessEvent.id.in_(ids)))
        }
        if ids
        else {}
    )
    settled = 0
    for t in open_thoughts:
        if t.dismissed_at is not None:
            t.outcome, t.outcome_at = "dismissed", t.dismissed_at
            settled += 1
            continue
        mine = [events[i] for i in t.event_ids or [] if i in events]
        if mine and await _acted(db, t, mine):
            t.outcome, t.outcome_at = "acted", now
            settled += 1
            continue
        if now - t.created_at < ACT_WINDOW:
            continue
        opened = False
        if t.surfaced:
            opened = bool(
                await db.scalar(
                    select(func.count())
                    .select_from(Notification)
                    .where(
                        Notification.principal_id == principal_id,
                        Notification.dedupe_key == f"mind:{t.id}",
                        Notification.read_at.is_not(None),
                    )
                )
            )
        t.outcome, t.outcome_at = ("opened" if opened else "ignored"), now
        settled += 1
    return settled


async def usefulness(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """Per rule: counts of each outcome over WINDOW and the usefulness score."""
    rows = (
        await db.execute(
            select(func.coalesce(Thought.rule, Thought.source), Thought.outcome, func.count())
            .where(
                Thought.principal_id == principal_id,
                Thought.created_at >= now - WINDOW,
                and_(Thought.outcome.is_not(None), Thought.outcome != "merged"),
            )
            .group_by(func.coalesce(Thought.rule, Thought.source), Thought.outcome)
        )
    ).all()
    out: dict[str, dict[str, Any]] = {}
    for rule, outcome, n in rows:
        r = out.setdefault(str(rule), {"acted": 0, "opened": 0, "ignored": 0, "dismissed": 0})
        if outcome in r:
            r[outcome] += int(n)
    for r in out.values():
        notes = sum(r[k] for k in WEIGHTS)
        r["notes"] = notes
        r["score"] = round(sum(WEIGHTS[k] * r[k] for k in WEIGHTS) / notes, 3) if notes else 0.0
    return out


async def learn(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """Settle outcomes and store each rule's usefulness. Returns the usefulness table."""
    await settle(db, principal_id, now)
    await db.flush()
    table = await usefulness(db, principal_id, now)
    for rule, data in table.items():
        await put_belief(db, principal_id, "rule", rule[:120], data, now)
    return table


async def rule_scores(db: AsyncSession, principal_id: uuid.UUID) -> dict[str, dict[str, Any]]:
    return {
        b.key: dict(b.data or {})
        for b in await db.scalars(
            select(MindBelief).where(
                MindBelief.principal_id == principal_id, MindBelief.kind == "rule"
            )
        )
    }


def adjustment(score_row: dict[str, Any] | None) -> tuple[int, bool]:
    """(importance change, may alert) for a rule with this usefulness row."""
    if not score_row or int(score_row.get("notes") or 0) < MIN_NOTES:
        return 0, True
    score = float(score_row.get("score") or 0.0)
    return max(-15, min(10, round(15 * score))), score > MUTE_BELOW
