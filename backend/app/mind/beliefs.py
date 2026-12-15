"""Beliefs: what is normal for this person, and how much a new event should matter given that.
Plain code, no model.

**Baselines** (recomputed at most hourly, kept in `mind_beliefs` as kind "baseline"):
- important mail per hour of the day, weekdays and weekends apart, over the last four weeks;
- how long the person takes to decide an approval (median, 90th percentile);
- how long the assistant's tasks take to finish;
- on how many of the last 7 days a morning brief was written, and whether meeting prep packs
  are being made (so "missing" means missing, not "never happens here").

**Appraisal** of each new event, after the attention score (app.mind.attention):
- Habituation: the same kind of thing about the same person, device or meeting title seen again
  and again this week fades (-5 per repeat after the first, at most -25). Things that need the
  person (overdue commitments, approvals, failed or blocked tasks, mail that needs a reply or
  is flagged) never fade.
- Surprise: an approval waiting much longer than the person usually takes gains +10.
- Goals: an event that touches a standing goal (app.mind.goals) gains +10.
Each adjustment is added to the event's reasons, so the "why" view can show it.
"""

from __future__ import annotations

import statistics
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Approval,
    AwarenessEvent,
    Brief,
    Meeting,
    MindBelief,
    Principal,
    Task,
)
from app.intelligence.reports import zone
from app.mind.goals import Goal, event_goals
from app.taskengine import state as S

REFRESH = timedelta(hours=1)
HISTORY = timedelta(days=28)
DURATIONS = timedelta(days=60)
MIN_DAYS = 7  # days of history before mail volume counts as known
MIN_SAMPLES = 5
HABITUATION_WINDOW = timedelta(days=7)
HABITUATION_STEP = 5
HABITUATION_MAX = 25
GOAL_BOOST = 10
SURPRISE_BOOST = 10
NEVER_FADE = {
    "commitment.overdue",
    "approval.new",
    "approval.waiting",
    "task.failed",
    "task.paused",
    "task.awaiting_approval",
    "intention.due",
}
ANCHORS = ("person:", "org:", "device:", "name:")


async def get_belief(
    db: AsyncSession, principal_id: uuid.UUID, kind: str, key: str
) -> MindBelief | None:
    return await db.scalar(
        select(MindBelief).where(
            MindBelief.principal_id == principal_id, MindBelief.kind == kind, MindBelief.key == key
        )
    )


async def put_belief(
    db: AsyncSession,
    principal_id: uuid.UUID,
    kind: str,
    key: str,
    data: dict[str, Any],
    now: datetime,
) -> None:
    await db.execute(
        insert(MindBelief)
        .values(
            id=uuid.uuid4(),
            principal_id=principal_id,
            kind=kind,
            key=key,
            data=data,
            updated_at=now,
        )
        .on_conflict_do_update(
            constraint="uq_mind_beliefs_key", set_={"data": data, "updated_at": now}
        )
    )


def _spread(values: list[float]) -> dict[str, Any]:
    if len(values) < MIN_SAMPLES:
        return {"n": len(values)}
    values = sorted(values)
    p90 = values[min(len(values) - 1, int(round(0.9 * (len(values) - 1))))]
    return {"n": len(values), "median": round(statistics.median(values), 2), "p90": round(p90, 2)}


async def compute_profile(db: AsyncSession, principal: Principal, now: datetime) -> dict[str, Any]:
    tz = zone(principal)
    pid = principal.id
    first = await db.scalar(
        select(func.min(AwarenessEvent.occurred_at)).where(AwarenessEvent.principal_id == pid)
    )
    start = max(first, now - HISTORY) if first else now
    days = max(0, (now - start).days)
    weekdays = weekends = 0
    for i in range(days):
        if (now - timedelta(days=i + 1)).astimezone(tz).weekday() >= 5:
            weekends += 1
        else:
            weekdays += 1
    counts = {"wd": [0] * 24, "we": [0] * 24}
    for (at,) in (
        await db.execute(
            select(AwarenessEvent.occurred_at).where(
                AwarenessEvent.principal_id == pid,
                AwarenessEvent.kind == "mail.important",
                AwarenessEvent.occurred_at >= start,
                AwarenessEvent.occurred_at < now - timedelta(hours=1),
            )
        )
    ).all():
        local = at.astimezone(tz)
        counts["we" if local.weekday() >= 5 else "wd"][local.hour] += 1
    mail = {
        "wd": [round(c / weekdays, 2) if weekdays else 0.0 for c in counts["wd"]],
        "we": [round(c / weekends, 2) if weekends else 0.0 for c in counts["we"]],
    }

    approvals = [
        (d - c).total_seconds() / 3600
        for c, d in (
            await db.execute(
                select(Approval.created_at, Approval.decided_at).where(
                    Approval.principal_id == pid,
                    Approval.decided_at.is_not(None),
                    Approval.decided_at >= now - DURATIONS,
                )
            )
        ).all()
        if d is not None and d >= c
    ]
    tasks = [
        (f - s).total_seconds() / 60
        for s, f in (
            await db.execute(
                select(func.coalesce(Task.started_at, Task.created_at), Task.finished_at).where(
                    Task.principal_id == pid,
                    Task.state == S.COMPLETED,
                    Task.finished_at.is_not(None),
                    Task.finished_at >= now - DURATIONS,
                )
            )
        ).all()
        if f is not None and f >= s
    ]
    local_today = now.astimezone(tz).date()
    brief_days = int(
        await db.scalar(
            select(func.count(func.distinct(Brief.brief_date))).where(
                Brief.principal_id == pid,
                Brief.kind == "daily",
                Brief.brief_date >= local_today - timedelta(days=7),
                Brief.brief_date < local_today,
            )
        )
        or 0
    )
    preps = int(
        await db.scalar(
            select(func.count())
            .select_from(Meeting)
            .where(
                Meeting.principal_id == pid,
                Meeting.prep_generated_at >= now - timedelta(days=14),
            )
        )
        or 0
    )
    return {
        "days": days,
        "mail_per_hour": mail,
        "approval_hours": _spread(approvals),
        "task_minutes": _spread(tasks),
        "brief_days_of_7": brief_days,
        "preps_14d": preps,
        "computed_at": now.isoformat(),
    }


async def profile(db: AsyncSession, principal: Principal, now: datetime) -> dict[str, Any]:
    """The person's baselines, recomputed when older than REFRESH."""
    row = await get_belief(db, principal.id, "baseline", "profile")
    if row is not None and now - row.updated_at < REFRESH and row.data:
        return dict(row.data)
    data = await compute_profile(db, principal, now)
    await put_belief(db, principal.id, "baseline", "profile", data, now)
    return data


def usual_mail(prof: dict[str, Any], local: datetime) -> float | None:
    """Important mail usually seen in this local hour, or None while still learning."""
    if int(prof.get("days") or 0) < MIN_DAYS:
        return None
    hours = (prof.get("mail_per_hour") or {}).get("we" if local.weekday() >= 5 else "wd")
    return float(hours[local.hour]) if hours else None


def _anchor(e: AwarenessEvent) -> str | None:
    for prefix in ANCHORS:
        for r in e.refs or []:
            if r.startswith(prefix):
                return r
    return None


def _never_fades(e: AwarenessEvent) -> bool:
    d = e.data or {}
    if e.kind in NEVER_FADE:
        return True
    return e.kind == "mail.important" and bool(
        d.get("needs_reply") or d.get("risk_flags") or d.get("priority") == "high"
    )


async def appraise(
    db: AsyncSession,
    principal: Principal,
    event_ids: list[int],
    goals: list[Goal],
    prof: dict[str, Any],
    now: datetime,
) -> None:
    """Adjust the salience of newly recorded events for habituation, surprise and goals."""
    if not event_ids:
        return
    events = list(await db.scalars(select(AwarenessEvent).where(AwarenessEvent.id.in_(event_ids))))
    approval = prof.get("approval_hours") or {}
    for e in events:
        delta = 0
        reasons = list(e.reasons or [])
        if not _never_fades(e):
            anchor = _anchor(e)
            conds = []
            if anchor:
                conds.append(AwarenessEvent.refs.contains([anchor]))
            if e.kind == "meeting.soon":
                conds.append(AwarenessEvent.subject == e.subject)
            if conds:
                same = or_(*conds)
                seen = int(
                    await db.scalar(
                        select(func.count())
                        .select_from(AwarenessEvent)
                        .where(
                            AwarenessEvent.principal_id == principal.id,
                            AwarenessEvent.kind == e.kind,
                            AwarenessEvent.id != e.id,
                            AwarenessEvent.occurred_at >= now - HABITUATION_WINDOW,
                            same,
                        )
                    )
                    or 0
                )
                if seen >= 2:
                    fade = min(HABITUATION_MAX, HABITUATION_STEP * (seen - 1))
                    delta -= fade
                    reasons.append(f"routine: seen {seen + 1} times this week (-{fade})")
        if e.kind == "approval.waiting" and int(approval.get("n") or 0) >= MIN_SAMPLES:
            hours = int((e.data or {}).get("hours") or 0)
            usual = float(approval.get("median") or 0)
            if hours > max(float(approval.get("p90") or 0), 2 * usual, 2):
                delta += SURPRISE_BOOST
                reasons.append(f"unusual: you usually decide within ~{max(1, round(usual))}h")
        touched = event_goals(e, goals)
        if touched:
            delta += GOAL_BOOST
            reasons.append(f"touches a goal: {touched[0].label}")
        if delta:
            e.salience = max(0, min(100, e.salience + delta))
            e.reasons = reasons
