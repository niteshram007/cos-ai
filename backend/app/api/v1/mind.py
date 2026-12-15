"""The Mind page: what the assistant noticed and thought in the background (app.mind)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep
from app.api.v1.tasks import EnqueueDep
from app.core.config import get_settings
from app.db.models import (
    AwarenessEvent,
    Episode,
    Intention,
    Principal,
    Reflection,
    Situation,
    Thought,
)
from app.intelligence.reports import zone
from app.mind import intentions, loop, reflection
from app.mind.beliefs import get_belief
from app.mind.feedback import MIN_NOTES, rule_scores
from app.mind.goals import goal_view, standing_goals
from app.mind.situations import situation_view

router = APIRouter(tags=["mind"])


async def _principal(db: DbDep, session: CurrentSession) -> Principal:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    return principal


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def thought_view(t: Thought) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "kind": t.kind,
        "text": t.text,
        "salience": t.salience,
        "event_ids": t.event_ids,
        "surfaced": t.surfaced,
        "dismissed": t.dismissed_at is not None,
        "created_at": _iso(t.created_at),
        "source": t.source,
        "rule": t.rule,
        "confidence": t.confidence,
        "situation_id": str(t.situation_id) if t.situation_id else None,
        "outcome": t.outcome,
        "why": t.why or {},
    }


def event_view(e: AwarenessEvent) -> dict[str, Any]:
    return {
        "id": e.id,
        "kind": e.kind,
        "subject": e.subject,
        "salience": e.salience,
        "reasons": e.reasons,
        "occurred_at": _iso(e.occurred_at),
        "appraised": e.appraised_at is not None,
    }


@router.get("/mind")
async def mind_state(
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    limit: int = Query(40, ge=1, le=200),
) -> dict[str, Any]:
    principal = await _principal(db, session)
    settings = get_settings()
    thoughts = list(
        await db.scalars(
            select(Thought)
            .where(Thought.principal_id == principal.id)
            .order_by(Thought.created_at.desc())
            .limit(limit)
        )
    )
    events = list(
        await db.scalars(
            select(AwarenessEvent)
            .where(AwarenessEvent.principal_id == principal.id)
            .order_by(AwarenessEvent.id.desc())
            .limit(limit)
        )
    )
    situations = list(
        await db.scalars(
            select(Situation)
            .where(Situation.principal_id == principal.id, Situation.status == "open")
            .order_by(
                Situation.focus_rank.asc().nulls_last(),
                Situation.focus_score.desc(),
                Situation.salience.desc(),
            )
            .limit(20)
        )
    )
    now = datetime.now(timezone.utc)
    promises = list(
        await db.scalars(
            select(Intention)
            .where(Intention.principal_id == principal.id, Intention.origin == "chat")
            .order_by(Intention.status != "open", Intention.created_at.desc())
            .limit(30)
        )
    )
    tz = zone(principal)
    diary = list(
        await db.scalars(
            select(Reflection)
            .where(Reflection.principal_id == principal.id)
            .order_by(Reflection.day.desc())
            .limit(7)
        )
    )
    episodes = list(
        await db.scalars(
            select(Episode)
            .where(Episode.principal_id == principal.id)
            .order_by(Episode.occurred_at.desc())
            .limit(20)
        )
    )
    baselines = await get_belief(db, principal.id, "baseline", "profile")
    quiet = await reflection.quiet_rules(db, principal.id)
    rules = [
        {
            "rule": rule,
            "label": "the model's own notes"
            if rule == "model"
            else reflection.RULE_LABELS.get(rule, rule.replace("_", " ")),
            **data,
            "learning": int(data.get("notes") or 0) < MIN_NOTES,
            "quiet": rule in quiet,
        }
        for rule, data in sorted(
            (await rule_scores(db, principal.id)).items(),
            key=lambda kv: -int(kv[1].get("notes") or 0),
        )
    ]
    return {
        "goals": [goal_view(g) for g in await standing_goals(db, principal, now)],
        "rules": rules,
        "baselines": baselines.data if baselines is not None else None,
        "diary": [reflection.reflection_view(r) for r in diary],
        "episodes": [reflection.episode_view(e, tz) for e in episodes],
        "reflect_hour": settings.mind_reflect_hour,
        "autonomy": settings.mind_autonomy,
        "promises": [intentions.intention_view(i, tz) for i in promises],
        "enabled": settings.mind_enabled,
        "thinking_available": bool(settings.anthropic_api_key),
        "pulse_minutes": max(1, settings.mind_pulse_seconds // 60),
        "think_threshold": settings.mind_think_threshold,
        "budget_usd": settings.mind_daily_budget_usd,
        "spent_today_usd": round(await loop.spent_today(db, redis, principal, now), 4),
        "thoughts": [thought_view(t) for t in thoughts],
        "situations": [situation_view(s) for s in situations],
        "events": [event_view(e) for e in events],
    }


@router.post("/mind/thoughts/{thought_id}/dismiss")
async def dismiss_thought(
    thought_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    principal = await _principal(db, session)
    if not await loop.dismiss(db, principal, thought_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    await db.commit()
    return {"id": str(thought_id), "dismissed": True}


@router.post("/mind/promises/{intention_id}/cancel")
async def cancel_promise(
    intention_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    principal = await _principal(db, session)
    if not await intentions.cancel(db, principal.id, intention_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    await db.commit()
    return {"id": str(intention_id), "status": "cancelled"}


@router.post("/mind/pulse")
async def pulse_now(
    session: CurrentSession, db: DbDep, redis: RedisDep, enqueue: EnqueueDep
) -> dict[str, Any]:
    """Run one pulse now for this person ("Think now"); at most once a minute."""
    principal = await _principal(db, session)
    settings = get_settings()
    if not settings.mind_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "mind_disabled")
    if not await redis.set(f"mind:pulse_now:{principal.id}", "1", nx=True, ex=60):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "try_again_in_a_minute")
    if settings.anthropic_api_key:
        from app.intelligence.llm import worker_llm

        async with worker_llm() as client:
            stats = await loop.pulse(db, redis, client, principal, enqueue=enqueue)
    else:
        stats = await loop.pulse(db, redis, None, principal, enqueue=enqueue)
    await db.commit()
    return stats


@router.post("/mind/reflect")
async def reflect_now(session: CurrentSession, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    """Reflect on today so far ("Reflect now"); at most once every 5 minutes. The nightly pass
    replaces it with the whole day."""
    principal = await _principal(db, session)
    settings = get_settings()
    if not settings.mind_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "mind_disabled")
    if not await redis.set(f"mind:reflect_now:{principal.id}", "1", nx=True, ex=300):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "try_again_in_a_few_minutes")
    now = datetime.now(timezone.utc)
    today = now.astimezone(zone(principal)).date()
    if settings.anthropic_api_key:
        from app.intelligence.llm import worker_llm

        async with worker_llm() as client:
            result = await reflection.reflect(
                db, redis, client, principal, today, now, complete=False
            )
    else:
        result = await reflection.reflect(db, redis, None, principal, today, now, complete=False)
    await db.commit()
    return result


@router.delete("/mind/episodes/{episode_id}")
async def forget_episode(
    episode_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    """Forget one remembered episode (the meeting, conversation or task itself is untouched)."""
    principal = await _principal(db, session)
    e = await db.get(Episode, episode_id)
    if e is None or e.principal_id != principal.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    # A later reflection on the same day must not bring it back.
    diary = await db.scalar(
        select(Reflection).where(Reflection.principal_id == principal.id, Reflection.day == e.day)
    )
    if diary is not None:
        stats = dict(diary.stats or {})
        stats["forgotten"] = sorted({*stats.get("forgotten", []), e.source})
        diary.stats = stats
    await db.delete(e)
    await db.commit()
    return {"id": str(episode_id), "forgotten": True}
