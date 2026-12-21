"""Intentions: what the assistant has undertaken to do later, and keeping those promises.

Kinds:
- reminder: tell the person something at a time ("remind me at 3 to call Ravi").
- watch: tell them when something appears, i.e. a newly noticed event whose subject contains all
  the watch terms ("tell me when the Acme contract comes in"). Expires after WATCH_DAYS.
- self_check: the mind loop's note to itself ("see whether Ravi replied by 4"). When due it
  comes back as an `intention.due` event, so the next thought sees it with fresh context and
  decides whether the person needs to hear anything. Never spoken directly.

A reminder or watch may carry `task_goal`: background work to start when it fires, under
`mind_autonomy` (suggest: only offer it; ask: start it with its plan waiting for approval;
auto: start it). Firing "speaks first": a notice in the conversation the promise came from (or
the most recent one) plus a notification.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.followups import NOTICE
from app.core.config import get_settings
from app.db.models import Conversation, ConversationMessage, Intention, Principal
from app.intelligence.notify import notify
from app.intelligence.reports import zone
from app.realtime.bus import publish_user
from app.taskengine.service import Enqueue, TaskError, TaskService

log = logging.getLogger(__name__)

WATCH_DAYS = 14
MAX_AHEAD = timedelta(days=90)
MAX_MIND_OPEN = 5  # self-checks the mind may have open at once
KINDS = ("reminder", "watch", "self_check")


class IntentionError(ValueError):
    pass


def parse_when(
    when: str | None, in_minutes: int | None, tz: ZoneInfo, now: datetime
) -> datetime | None:
    """`when` is ISO 8601; without an offset it is the person's local time."""
    if in_minutes is not None:
        if in_minutes < 1:
            raise IntentionError("in_minutes must be at least 1")
        return now + timedelta(minutes=in_minutes)
    if not when:
        return None
    try:
        at = datetime.fromisoformat(when.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise IntentionError("when must be an ISO 8601 date and time") from exc
    if at.tzinfo is None:
        at = at.replace(tzinfo=tz)
    return at.astimezone(timezone.utc)


def _terms(terms: list[str] | None) -> list[str]:
    out = []
    for t in terms or []:
        t = " ".join(str(t).split()).casefold()[:60]
        if len(t) >= 2 and t not in out:
            out.append(t)
    return out[:6]


async def create(
    db: AsyncSession,
    principal_id: uuid.UUID,
    *,
    kind: str,
    text: str,
    origin: str,
    due_at: datetime | None = None,
    watch_terms: list[str] | None = None,
    task_goal: str | None = None,
    conversation_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> Intention:
    now = now or datetime.now(timezone.utc)
    text = " ".join(text.split())[:500]
    terms = _terms(watch_terms)
    if kind not in KINDS:
        raise IntentionError(f"kind must be one of {', '.join(KINDS)}")
    if not text:
        raise IntentionError("say what to tell the user")
    if kind in ("reminder", "self_check"):
        if due_at is None:
            raise IntentionError("a reminder needs a time (when or in_minutes)")
        if due_at <= now - timedelta(minutes=1):
            raise IntentionError("that time has already passed")
        if due_at - now > MAX_AHEAD:
            raise IntentionError("reminders can be at most 90 days ahead")
    if kind == "watch" and not terms:
        raise IntentionError("a watch needs words to look for (watch_for)")
    open_count = int(
        await db.scalar(
            select(func.count())
            .select_from(Intention)
            .where(
                Intention.principal_id == principal_id,
                Intention.status == "open",
                Intention.origin == origin,
            )
        )
        or 0
    )
    limit = MAX_MIND_OPEN if origin == "mind" else get_settings().mind_max_open_intentions
    if open_count >= limit:
        raise IntentionError(f"too many open promises ({open_count}); cancel some first")
    intention = Intention(
        principal_id=principal_id,
        kind=kind,
        text=text,
        due_at=due_at,
        watch_terms=terms,
        expires_at=(due_at or now) + timedelta(days=WATCH_DAYS) if kind == "watch" else None,
        task_goal=(task_goal or "").strip()[:4000] or None,
        origin=origin,
        conversation_id=conversation_id,
        status="open",
        created_at=now,
    )
    db.add(intention)
    await db.flush()
    return intention


async def cancel(db: AsyncSession, principal_id: uuid.UUID, intention_id: uuid.UUID) -> bool:
    i = await db.get(Intention, intention_id)
    if i is None or i.principal_id != principal_id or i.status != "open":
        return False
    i.status = "cancelled"
    return True


async def open_intentions(
    db: AsyncSession, principal_id: uuid.UUID, *, origin: str | None = None, limit: int = 50
) -> list[Intention]:
    stmt = select(Intention).where(
        Intention.principal_id == principal_id, Intention.status == "open"
    )
    if origin:
        stmt = stmt.where(Intention.origin == origin)
    return list(await db.scalars(stmt.order_by(Intention.due_at.asc().nulls_last()).limit(limit)))


def intention_view(i: Intention, tz: ZoneInfo | None = None) -> dict[str, Any]:
    def iso(dt: datetime | None) -> str | None:
        if dt is None:
            return None
        return (dt.astimezone(tz) if tz else dt).isoformat()

    return {
        "id": str(i.id),
        "kind": i.kind,
        "text": i.text,
        "due_at": iso(i.due_at),
        "watch_for": i.watch_terms,
        "expires_at": iso(i.expires_at),
        "task_goal": i.task_goal,
        "origin": i.origin,
        "status": i.status,
        "result": i.result,
        "created_at": iso(i.created_at),
        "fired_at": iso(i.fired_at),
    }


def matches(i: Intention, subject: str) -> bool:
    s = subject.casefold()
    return bool(i.watch_terms) and all(t in s for t in i.watch_terms)


async def keep_promises(
    db: AsyncSession,
    redis: Redis | None,
    principal: Principal,
    new_events: list[tuple[int, str, str]],
    now: datetime,
    enqueue: Enqueue | None = None,
) -> tuple[int, list[tuple[str, str, dict[str, Any]]]]:
    """Fire what is due or matched. Returns (fired count, self-check events to record)."""
    fired = 0
    self_checks: list[tuple[str, str, dict[str, Any]]] = []
    for i in await open_intentions(db, principal.id, limit=200):
        if i.kind == "watch":
            if i.expires_at is not None and i.expires_at <= now:
                i.status, i.result = "expired", "nothing matching appeared"
                continue
            hit = next(
                (
                    subject
                    for _id, kind, subject in new_events
                    if not kind.startswith("intention.") and matches(i, subject)
                ),
                None,
            )
            if hit is None:
                continue
            await fire(db, redis, principal, i, now, enqueue, matched=hit)
            fired += 1
        elif i.due_at is not None and i.due_at <= now:
            if i.kind == "self_check":
                i.status, i.fired_at, i.result = "done", now, "handed back to the mind"
                self_checks.append((i.text, f"intent:{i.id}", {"intention_id": str(i.id)}))
            else:
                await fire(db, redis, principal, i, now, enqueue)
            fired += 1
    return fired, self_checks


async def fire(
    db: AsyncSession,
    redis: Redis | None,
    principal: Principal,
    i: Intention,
    now: datetime,
    enqueue: Enqueue | None,
    matched: str | None = None,
) -> None:
    conv = await _conversation(db, principal.id, i.conversation_id)
    if i.kind == "watch":
        text = f"**Heads up:** {i.text}" + (f"\n\nJust came in: “{matched}”" if matched else "")
        title = f"Heads up: {i.text}"
    else:
        text, title = f"**Reminder:** {i.text}", f"Reminder: {i.text}"
    result = matched or "reminded"
    if i.task_goal:
        note, task_id = await _start_work(db, redis, principal, i, conv, enqueue)
        text += f"\n\n{note}"
        if task_id:
            result = f"{result}; started task {task_id}"
    i.status, i.fired_at, i.result = "done", now, result[:500]
    await speak(db, redis, principal.id, conv, text, {"intention_id": str(i.id)})
    await notify(
        db,
        principal.id,
        kind="promise",
        title=title[:120],
        body=matched,
        link=f"/app/chat?c={conv.id}" if conv else "/app/mind",
        dedupe_key=f"intent:{i.id}",
    )


async def _start_work(
    db: AsyncSession,
    redis: Redis | None,
    principal: Principal,
    i: Intention,
    conv: Conversation | None,
    enqueue: Enqueue | None,
) -> tuple[str, str | None]:
    mode = get_settings().mind_autonomy
    goal = i.task_goal or ""
    if mode == "suggest" or redis is None or enqueue is None:
        return f"Want me to start on it? Planned work: {goal[:300]}", None
    try:
        task = await TaskService(db, redis, enqueue).create(
            principal.id,
            goal=goal,
            autonomy="auto" if mode == "auto" else "ask_plan",
            origin="mind",
            origin_conversation_id=conv.id if conv else None,
        )
    except TaskError as exc:
        log.warning("promise %s: could not start its work (%s)", i.id, exc.message)
        return f"I couldn't start the planned work ({exc.message}).", None
    if mode == "auto":
        return f"I've started on it: **{task.title}**.", str(task.id)
    return (
        f"I've prepared the work (**{task.title}**); approve its plan in Approvals and I'll go.",
        str(task.id),
    )


async def _conversation(
    db: AsyncSession, principal_id: uuid.UUID, conversation_id: uuid.UUID | None
) -> Conversation | None:
    if conversation_id is not None:
        conv = await db.get(Conversation, conversation_id)
        if conv is not None and conv.principal_id == principal_id:
            return conv
    return await db.scalar(
        select(Conversation)
        .where(Conversation.principal_id == principal_id)
        .order_by(Conversation.updated_at.desc())
        .limit(1)
    )


async def speak(
    db: AsyncSession,
    redis: Redis | None,
    principal_id: uuid.UUID,
    conv: Conversation | None,
    text: str,
    extra: dict[str, Any],
) -> None:
    """Say something first: a visible assistant notice in the conversation (kept out of the
    model's replayed history, like task follow-ups) and a live push to open apps."""
    if conv is None:
        return
    db.add(
        ConversationMessage(
            conversation_id=conv.id,
            role="assistant",
            content=[{"type": "text", "text": text}],
            visible=True,
            meta={"text": text, "kind": NOTICE, **extra},
        )
    )
    conv.updated_at = func.now()
    if redis is not None:
        await publish_user(
            redis,
            principal_id,
            "conversation.notice",
            {"conversation_id": str(conv.id), "text": text, **extra},
        )


def local_tz(principal: Principal) -> ZoneInfo:
    return zone(principal)
