"""Expectations: rules about what should have happened and didn't, or is out of the ordinary.
Plain code; they read the database and the person's baselines (app.mind.beliefs), so they live
apart from the pure rules in app.mind.reasoner and produce the same Ideas.

- no_prep: a meeting in focus starts within the prep lead time and has no prep pack, though
  prep packs are normally made for this person.
- brief_missing: an hour past the usual brief time there is no morning brief, though there was
  one on most of the last 7 days.
- device_silent: a device that is normally around has not been online for a day (a phone or
  tablet: three days).
- task_slow: a task has been running far longer than tasks usually take.
- unusual_mail: far more important mail this past hour than usual at this time.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import AwarenessEvent, Brief, Device, Meeting, Principal, SourceItem, Task
from app.intelligence.brief import brief_time
from app.intelligence.reports import zone
from app.mind.beliefs import MIN_SAMPLES, usual_mail
from app.mind.reasoner import Idea
from app.mind.situations import Bound
from app.taskengine import state as S

BRIEF_GRACE = timedelta(hours=1)
SILENT_AFTER = {"desktop": timedelta(days=1), "mobile": timedelta(days=3)}
SILENT_FORGET = timedelta(days=14)  # offline longer than this: not "normally around" any more
TASK_SLOW_MIN = timedelta(minutes=30)
TASK_SLOW_DEFAULT = timedelta(hours=2)  # while task durations are still being learned
MAIL_SURGE_MIN = 3


def _q(s: str | None, n: int = 70) -> str:
    s = " ".join((s or "").split())
    return "“" + (s if len(s) <= n else s[: n - 1].rstrip() + "…") + "”"


def _span(td: timedelta) -> str:
    minutes = int(td.total_seconds() // 60)
    if minutes < 90:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h"
    return f"{hours // 24} days"


async def expectation_ideas(
    db: AsyncSession,
    principal: Principal,
    focus: list[Bound],
    prof: dict,
    now: datetime,
) -> list[Idea]:
    ideas: list[Idea] = []
    ideas += await _no_prep(db, focus, prof, now, principal)
    ideas += await _brief_missing(db, principal, prof, now)
    ideas += await _device_silent(db, principal, now)
    ideas += await _task_slow(db, principal, prof, now)
    ideas += await _unusual_mail(db, principal, prof, now)
    return ideas


async def _no_prep(
    db: AsyncSession, focus: list[Bound], prof: dict, now: datetime, principal: Principal
) -> list[Idea]:
    if int(prof.get("preps_14d") or 0) < 1:
        return []  # prep packs are not made for this person: nothing is missing
    lead = timedelta(minutes=get_settings().prep_lead_minutes)
    tz = zone(principal)
    out = []
    for sit in focus:
        for e in sit.events:
            if e.kind != "meeting.soon":
                continue
            ref = next((r for r in e.refs or [] if r.startswith("meeting:")), None)
            if ref is None:
                continue
            try:
                item = await db.get(SourceItem, uuid.UUID(ref.split(":", 1)[1]))
            except ValueError:
                continue
            if item is None or item.is_deleted or len(item.participant_person_ids or []) < 2:
                continue
            extra = item.extra or {}
            if (
                str(extra.get("is_cancelled")).lower() == "true"
                or str(extra.get("is_all_day")).lower() == "true"
            ):
                continue
            left = item.occurred_at - now
            if not (timedelta(0) < left <= lead):
                continue
            meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == item.id))
            if meeting is not None and meeting.prep is not None:
                continue
            at = item.occurred_at.astimezone(tz).strftime("%H:%M")
            out.append(
                Idea(
                    "no_prep",
                    f"no_prep:{ref}",
                    "concern",
                    f"{_q(item.subject or 'Meeting')} starts at {at} (in {_span(left)}) and has "
                    "no prep pack yet.",
                    65,
                    0.9,
                    [e.id],
                    situation=sit,
                )
            )
    return out


async def _brief_missing(
    db: AsyncSession, principal: Principal, prof: dict, now: datetime
) -> list[Idea]:
    if int(prof.get("brief_days_of_7") or 0) < 3:
        return []
    tz = zone(principal)
    local = now.astimezone(tz)
    usual = brief_time(principal)
    due = datetime.combine(local.date(), usual, tz) + BRIEF_GRACE
    if local < due or local.hour >= 18:
        return []
    have = await db.scalar(
        select(func.count())
        .select_from(Brief)
        .where(
            Brief.principal_id == principal.id,
            Brief.kind == "daily",
            Brief.brief_date == local.date(),
        )
    )
    if have:
        return []
    return [
        Idea(
            "brief_missing",
            f"brief_missing:{local.date().isoformat()}",
            "observation",
            f"This morning's brief hasn't been written yet; it is usually ready by "
            f"{usual.strftime('%H:%M')}.",
            50,
            0.85,
            [],
        )
    ]


async def _device_silent(db: AsyncSession, principal: Principal, now: datetime) -> list[Idea]:
    tz = zone(principal)
    out = []
    for d in await db.scalars(
        select(Device).where(
            Device.principal_id == principal.id,
            Device.status == "active",
            Device.last_seen_at.is_not(None),
        )
    ):
        after = SILENT_AFTER.get(d.kind)
        if after is None or d.last_seen_at is None:
            continue
        gone = now - d.last_seen_at
        if not (after <= gone <= SILENT_FORGET):
            continue
        level = (
            "week" if gone >= timedelta(days=7) else "days" if gone >= timedelta(days=3) else "day"
        )
        seen = d.last_seen_at.astimezone(tz)
        out.append(
            Idea(
                "device_silent",
                f"device_silent:device:{d.id}:{level}",
                "observation",
                f"{_q(d.name, 60)} hasn't been online for {_span(gone)} (last seen "
                f"{seen.strftime('%a %d %b %H:%M')}).",
                45,
                0.9,
                [],
            )
        )
    return out


async def _task_slow(
    db: AsyncSession, principal: Principal, prof: dict, now: datetime
) -> list[Idea]:
    usual = prof.get("task_minutes") or {}
    if int(usual.get("n") or 0) >= MIN_SAMPLES:
        median = timedelta(minutes=float(usual.get("median") or 0))
        limit = max(TASK_SLOW_MIN, 3 * median, timedelta(minutes=float(usual.get("p90") or 0)))
        typical = f"tasks usually take about {_span(median)}"
    else:
        limit = TASK_SLOW_DEFAULT
        typical = "longer than expected"
    out = []
    for t in await db.scalars(
        select(Task).where(Task.principal_id == principal.id, Task.state == S.RUNNING)
    ):
        began = t.started_at or t.created_at
        took = now - began
        if took < limit:
            continue
        level = int(took / limit)  # noted again each time it doubles past the limit
        out.append(
            Idea(
                "task_slow",
                f"task_slow:task:{t.id}:{min(level, 8)}",
                "concern",
                f"{_q(t.title)} has been running for {_span(took)}; {typical}.",
                60,
                0.8 if int(usual.get("n") or 0) >= MIN_SAMPLES else 0.6,
                [],
            )
        )
    return out


async def _unusual_mail(
    db: AsyncSession, principal: Principal, prof: dict, now: datetime
) -> list[Idea]:
    usual = usual_mail(prof, now.astimezone(zone(principal)))
    if usual is None:
        return []
    rows = list(
        await db.scalars(
            select(AwarenessEvent.id).where(
                AwarenessEvent.principal_id == principal.id,
                AwarenessEvent.kind == "mail.important",
                AwarenessEvent.occurred_at > now - timedelta(hours=1),
            )
        )
    )
    n = len(rows)
    if n < MAIL_SURGE_MIN or n < 3 * usual + 2:
        return []
    about = "almost none" if usual < 0.5 else f"about {round(usual)}"
    return [
        Idea(
            "unusual_mail",
            f"unusual_mail:{now.strftime('%Y%m%d%H')}",
            "observation",
            f"{n} important emails arrived in the last hour; at this time you usually get {about}.",
            60,
            0.8,
            rows[:15],
        )
    ]
