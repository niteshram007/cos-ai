"""Each person's monthly AI allowance on the organisation's Claude key.

Counts what the admin's AI usage page counts this calendar month (UTC): chat replies, reports
and the background assistant (thoughts and reflections). Replies made with a person's own Claude
key or a model endpoint are not counted (they don't spend the organisation's credit). At the cap,
chat answers with a short notice instead of calling the model, and reports and the background
assistant's model calls pause until the 1st.

The limit: the person's own (Admin → People: an amount, or 0 for none) or else the organisation's
default (Admin → Settings, falling back to AI_MONTHLY_CAP_USD; 0 = no limit), plus any top-ups for
this month. Meeting notes are not counted. A person at the limit can ask for more.

The cost of deleted chats still counts (ai_usage_kept, 2026-12-21): deleting chats used to lower
the spend and so lift a person back under their limit.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.pricing import cost
from app.core import org_settings
from app.db.models import (
    AccessGrant,
    AllowanceRequest,
    AllowanceTopup,
    Conversation,
    ConversationMessage,
    Reflection,
    Report,
    Thought,
    UsageKept,
)

log = logging.getLogger(__name__)

# Chat replies recorded with these providers were not paid with the organisation's key.
NOT_ORG = frozenset({"anthropic", "endpoint", "custom"})
CACHE_SECONDS = 60


def month_start(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def renews_on(now: datetime) -> datetime:
    start = month_start(now)
    return (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )


async def month_spend(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> float:
    """Estimated spend on the organisation's key since the 1st of this month (UTC), in USD."""
    start = month_start(now)
    total = 0.0
    rows = await db.execute(
        select(ConversationMessage.meta)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .where(
            Conversation.principal_id == principal_id,
            ConversationMessage.role == "assistant",
            ConversationMessage.created_at >= start,
        )
    )
    for (meta,) in rows:
        meta = meta or {}
        if meta.get("kind") == "notice" or meta.get("provider") in NOT_ORG:
            continue
        total += cost(meta.get("model"), meta.get("usage"))
    for model, usage in await db.execute(
        select(Report.model, Report.usage).where(
            Report.principal_id == principal_id, Report.created_at >= start
        )
    ):
        total += cost(model, usage)
    for table in (Thought, Reflection):
        spent = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0.0)).where(
                table.principal_id == principal_id, table.created_at >= start
            )
        )
        total += float(spent or 0.0)
    kept = await db.scalar(
        select(func.coalesce(func.sum(UsageKept.cost_usd), 0)).where(
            UsageKept.principal_id == principal_id,
            UsageKept.org_key.is_(True),
            UsageKept.kind != "meetings",
            UsageKept.day >= start.date(),
        )
    )
    total += float(kept or 0)
    return total


async def limit_for(db: AsyncSession, principal_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """This person's limit this month: {"cap_usd" (0 = no limit), "base_usd", "topup_usd",
    "source": "default" | "custom" | "none"}. Their own limit (Admin → People) wins over the
    organisation's default; top-ups add to it for this month only."""
    row = (
        await db.execute(
            select(AccessGrant.ai_monthly_cap_usd).where(AccessGrant.principal_id == principal_id)
        )
    ).first()
    personal = row[0] if row else None
    if personal is None:
        base, source = float(org_settings.value("ai_monthly_cap_usd")), "default"
    else:
        base, source = float(personal), "custom"
    if base <= 0:
        return {"cap_usd": 0.0, "base_usd": 0.0, "topup_usd": 0.0, "source": "none"}
    topup = float(
        await db.scalar(
            select(func.coalesce(func.sum(AllowanceTopup.amount_usd), 0)).where(
                AllowanceTopup.principal_id == principal_id,
                AllowanceTopup.month == month_start(now).date(),
            )
        )
        or 0
    )
    return {
        "cap_usd": round(base + topup, 2),
        "base_usd": round(base, 2),
        "topup_usd": round(topup, 2),
        "source": source,
    }


def cache_key(principal_id: uuid.UUID, now: datetime) -> str:
    return f"allowance:{principal_id}:{month_start(now):%Y%m}"


async def forget(redis: Redis | None, principal_id: uuid.UUID) -> None:
    """Drop the cached spend so a change shows at once."""
    if redis is not None:
        await redis.delete(cache_key(principal_id, datetime.now(timezone.utc)))


async def status(
    db: AsyncSession, redis: Redis | None, principal_id: uuid.UUID, now: datetime | None = None
) -> dict[str, Any]:
    """{"cap_usd", "base_usd", "topup_usd", "source", "spent_usd", "left_usd", "percent",
    "reached", "renews_on"}; cap 0 = no limit. Spend is cached CACHE_SECONDS; the limit is not.
    Crossing 80% or 100% queues a notification (once per month and limit)."""
    now = now or datetime.now(timezone.utc)
    limit = await limit_for(db, principal_id, now)
    cap = limit["cap_usd"]
    key = cache_key(principal_id, now)
    cached = await redis.get(key) if redis is not None else None
    if cached is not None:
        spent = float(cached)
    else:
        spent = await month_spend(db, principal_id, now)
        if redis is not None:
            await redis.set(key, f"{spent:.6f}", ex=CACHE_SECONDS)
            await _alerts(redis, principal_id, spent, cap, now)
    return {
        **limit,
        "spent_usd": round(spent, 4),
        "left_usd": round(max(cap - spent, 0.0), 4) if cap > 0 else None,
        "percent": round(100 * spent / cap, 1) if cap > 0 else None,
        "reached": cap > 0 and spent >= cap,
        "renews_on": renews_on(now).date().isoformat(),
    }


async def _alerts(
    redis: Redis, principal_id: uuid.UUID, spent: float, cap: float, now: datetime
) -> None:
    if cap <= 0 or spent < 0.8 * cap:
        return
    level = 100 if spent >= cap else 80
    flag = f"allowance-alert:{principal_id}:{month_start(now):%Y%m}:{level}:{cap:.2f}"
    if not await redis.set(flag, "1", nx=True, ex=35 * 24 * 3600):
        return
    try:
        from app.workers.celery_app import celery_app

        celery_app.send_task(
            "admin.allowance_alert",
            kwargs={"principal_id": str(principal_id), "level": level, "cap_usd": cap},
        )
    except Exception:  # noqa: BLE001 - an alert must never break chat
        await redis.delete(flag)


async def reached(
    db: AsyncSession, redis: Redis | None, principal_id: uuid.UUID, now: datetime | None = None
) -> bool:
    return bool((await status(db, redis, principal_id, now))["reached"])


def notice(state: dict[str, Any]) -> str:
    renew = datetime.fromisoformat(state["renews_on"]).strftime("%-d %B")
    return (
        f"You've used this month's AI allowance (${state['cap_usd']:g}), so I can't answer "
        f"with the AI model until it renews on {renew}. Your meetings, transcripts and other "
        'pages keep working. If you need more, use "Ask for more" under AI spend in the side '
        "panel (or Settings → AI model), or add your own Claude key there."
    )


# --- asking for more ---------------------------------------------------------------------------


class RequestError(ValueError):
    pass


def request_view(r: AllowanceRequest) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "principal_id": str(r.principal_id),
        "month": r.month.isoformat(),
        "amount_usd": float(r.amount_usd),
        "reason": r.reason,
        "status": r.status,
        "decision": r.decision,
        "granted_usd": float(r.granted_usd) if r.granted_usd is not None else None,
        "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        "note": r.note,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


async def pending_request(
    db: AsyncSession, principal_id: uuid.UUID, now: datetime | None = None
) -> AllowanceRequest | None:
    now = now or datetime.now(timezone.utc)
    return await db.scalar(
        select(AllowanceRequest).where(
            AllowanceRequest.principal_id == principal_id,
            AllowanceRequest.month == month_start(now).date(),
            AllowanceRequest.status == "pending",
        )
    )


async def ask_for_more(
    db: AsyncSession, principal_id: uuid.UUID, amount_usd: float, reason: str | None
) -> AllowanceRequest:
    """A person's request for more this month (one pending at a time). The caller commits,
    then calls `announce_request`."""
    now = datetime.now(timezone.utc)
    if await pending_request(db, principal_id, now) is not None:
        raise RequestError("you already asked this month; an administrator will answer")
    limit = await limit_for(db, principal_id, now)
    if limit["cap_usd"] <= 0:
        raise RequestError("you have no monthly limit")
    req = AllowanceRequest(
        principal_id=principal_id,
        month=month_start(now).date(),
        amount_usd=Decimal(str(round(amount_usd, 2))),
        reason=(reason or "").strip()[:500] or None,
        status="pending",
    )
    db.add(req)
    await db.flush()
    return req


def announce_request(req: AllowanceRequest) -> None:
    """Tell the admins (a worker writes the notifications)."""
    try:
        from app.workers.celery_app import celery_app

        celery_app.send_task(
            "admin.allowance_alert",
            kwargs={
                "principal_id": str(req.principal_id),
                "level": 0,
                "cap_usd": float(req.amount_usd),
                "request_id": str(req.id),
            },
        )
    except Exception:  # noqa: BLE001 - the request is saved; admins also see it in the console
        log.warning("could not queue the allowance request alert", exc_info=True)
