"""Agent presence: the home screen briefing (situation + things needing attention) and the
long-term memory the agent keeps about the user (view, add, edit, pin, delete)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent import allowance
from app.agent.capabilities import microsoft_connected
from app.agent.knowledge import CATEGORIES, Category, add_fact, clean, fact_view, list_facts
from app.agent.pricing import cost
from app.agent.situation import attention_items, build_situation
from app.api.deps import CurrentSession, DbDep, RedisDep
from app.audit.writer import write_audit
from app.db.models import (
    Conversation,
    ConversationMessage,
    KnowledgeFact,
    Meeting,
    Principal,
    Reflection,
    Report,
    Thought,
)

router = APIRouter(prefix="/agent", tags=["agent"])


def _greeting(tz: str) -> str:
    try:
        hour = datetime.now(ZoneInfo(tz)).hour
    except (ZoneInfoNotFoundError, ValueError):
        hour = datetime.now().hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"


@router.get("/briefing")
async def briefing(session: CurrentSession, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    connected = await microsoft_connected(db, principal.id)
    sit = await build_situation(db, redis, principal.id, microsoft=connected)
    facts = await list_facts(db, principal.id)
    name = (principal.display_name or principal.email.split("@")[0]).split(" ")[0]
    return {
        "greeting": f"{_greeting(principal.timezone)}, {name.capitalize()}",
        "situation": sit,
        "attention": attention_items(sit),
        "memory_count": len(facts),
    }


class FactIn(BaseModel):
    content: str = Field(min_length=3, max_length=500)
    category: Category = "fact"
    pinned: bool = False


class FactPatch(BaseModel):
    content: str | None = Field(default=None, min_length=3, max_length=500)
    category: Category | None = None
    pinned: bool | None = None


async def _owned(db: DbDep, session: CurrentSession, fact_id: uuid.UUID) -> KnowledgeFact:
    fact = await db.get(KnowledgeFact, fact_id)
    if fact is None or fact.principal_id != session.principal_uuid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return fact


@router.get("/memory")
async def memory(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    facts = await list_facts(db, session.principal_uuid)
    return {"facts": [fact_view(f) for f in facts], "categories": list(CATEGORIES)}


@router.post("/memory", status_code=status.HTTP_201_CREATED)
async def add_memory(body: FactIn, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    try:
        fact, _ = await add_fact(
            db,
            session.principal_uuid,
            body.content,
            body.category,
            source="user",
            pinned=body.pinned,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await write_audit(
        db,
        action="memory.added",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=str(fact.id),
    )
    await db.commit()
    await db.refresh(fact)
    return fact_view(fact)


@router.patch("/memory/{fact_id}")
async def edit_memory(
    fact_id: uuid.UUID, body: FactPatch, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    fact = await _owned(db, session, fact_id)
    if body.content is not None:
        fact.content = clean(body.content)
    if body.category is not None:
        fact.category = body.category
    if body.pinned is not None:
        fact.pinned = body.pinned
    await db.commit()
    await db.refresh(fact)
    return fact_view(fact)


@router.delete("/memory/{fact_id}")
async def delete_memory(fact_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, str]:
    fact = await _owned(db, session, fact_id)
    await db.delete(fact)
    await write_audit(
        db,
        action="memory.deleted",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=str(fact_id),
    )
    await db.commit()
    return {"status": "deleted"}


def _empty_usage() -> dict[str, Any]:
    return {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cost_usd": 0.0,
        "by_tier": {"local": 0, "light": 0, "standard": 0, "deep": 0},
    }


def _add(total: dict[str, Any], model: str | None, usage: dict[str, Any] | None) -> None:
    if not usage:
        return
    total["requests"] += 1
    total["input_tokens"] += int(usage.get("input_tokens") or 0) + int(
        usage.get("cache_creation_input_tokens") or 0
    )
    total["output_tokens"] += int(usage.get("output_tokens") or 0)
    total["cache_read_tokens"] += int(usage.get("cache_read_input_tokens") or 0)
    total["cost_usd"] += cost(model, usage)


@router.get("/usage")
async def usage(session: CurrentSession, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    """Tokens and estimated cost today and this month (the user's timezone), and the monthly AI
    allowance on the organisation's key (`allowance`, see app.agent.allowance)."""
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    try:
        tz = ZoneInfo(principal.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    local_now = datetime.now(tz)
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    out = {"today": _empty_usage(), "month": _empty_usage()}
    rows = await db.execute(
        select(ConversationMessage.meta, ConversationMessage.created_at)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .where(
            Conversation.principal_id == principal.id,
            ConversationMessage.role == "assistant",
            ConversationMessage.created_at >= month_start,
        )
    )
    for meta, created in rows:
        meta = meta or {}
        if meta.get("kind") == "notice":
            continue
        buckets = [out["month"]] + ([out["today"]] if created >= day_start else [])
        tier = meta.get("tier") or "standard"
        for b in buckets:
            _add(b, meta.get("model"), meta.get("usage"))
            # Count replies per tier (one visible reply per turn; tool steps aren't replies).
            if meta.get("text") and tier in b["by_tier"]:
                b["by_tier"][tier] += 1
    parts = {"chat": out["month"]["cost_usd"], "reports": 0.0, "meetings": 0.0, "background": 0.0}
    for model, rep_usage, created in await db.execute(
        select(Report.model, Report.usage, Report.created_at).where(
            Report.principal_id == principal.id, Report.created_at >= month_start
        )
    ):
        for b in [out["month"]] + ([out["today"]] if created >= day_start else []):
            _add(b, model, rep_usage)
        parts["reports"] += cost(model, rep_usage)
    # Meeting summaries and notes (the cost is kept with the digest from 2026-12-18).
    for digest, created in await db.execute(
        select(Meeting.digest, Meeting.digest_generated_at).where(
            Meeting.principal_id == principal.id, Meeting.digest_generated_at >= month_start
        )
    ):
        if not isinstance(digest, dict) or not digest.get("usage"):
            continue
        for b in [out["month"]] + ([out["today"]] if created >= day_start else []):
            _add(b, digest.get("model"), digest["usage"])
        parts["meetings"] += cost(digest.get("model"), digest["usage"])
    # The background assistant (thoughts and reflections) records only its cost.
    for table in (Thought, Reflection):
        for spent, created in await db.execute(
            select(table.cost_usd, table.created_at).where(
                table.principal_id == principal.id, table.created_at >= month_start
            )
        ):
            for b in [out["month"]] + ([out["today"]] if created >= day_start else []):
                b["cost_usd"] += float(spent or 0.0)
            parts["background"] += float(spent or 0.0)
    for b in out.values():
        b["cost_usd"] = round(b["cost_usd"], 4)
    return {
        **out,
        "month_parts": {k: round(v, 4) for k, v in parts.items()},
        "allowance": await _allowance_with_request(db, redis, principal.id),
    }


async def _allowance_with_request(
    db: DbDep, redis: RedisDep, principal_id: uuid.UUID
) -> dict[str, Any]:
    state = await allowance.status(db, redis, principal_id)
    pending = await allowance.pending_request(db, principal_id)
    return {**state, "request": allowance.request_view(pending) if pending else None}


class AllowanceAsk(BaseModel):
    amount_usd: float = Field(default=5.0, gt=0, le=500)
    reason: str | None = Field(default=None, max_length=500)


@router.post("/allowance-requests", status_code=status.HTTP_201_CREATED)
async def ask_for_more_allowance(
    body: AllowanceAsk, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    """Ask an administrator for more AI allowance this month (one request at a time)."""
    try:
        req = await allowance.ask_for_more(db, session.principal_uuid, body.amount_usd, body.reason)
    except allowance.RequestError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await write_audit(
        db,
        action="allowance.requested",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=None,
        details={"amount_usd": round(body.amount_usd, 2), "request_id": str(req.id)},
    )
    await db.commit()
    allowance.announce_request(req)
    return allowance.request_view(req)


@router.get("/allowance-requests")
async def my_allowance_requests(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    from app.db.models import AllowanceRequest

    rows = await db.scalars(
        select(AllowanceRequest)
        .where(AllowanceRequest.principal_id == session.principal_uuid)
        .order_by(AllowanceRequest.created_at.desc())
        .limit(5)
    )
    return {"requests": [allowance.request_view(r) for r in rows]}
