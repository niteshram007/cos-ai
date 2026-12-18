"""Each person's monthly AI allowance on the organisation's Claude key.

Counts what the admin's AI usage page counts this calendar month (UTC): chat replies, reports
and the background assistant (thoughts and reflections). Replies made with a person's own Claude
key or a model endpoint are not counted (they don't spend the organisation's credit). At the cap,
chat answers with a short notice instead of calling the model, and reports and the background
assistant's model calls pause until the 1st. AI_MONTHLY_CAP_USD=0 turns the cap off.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.pricing import cost
from app.core.config import get_settings
from app.db.models import Conversation, ConversationMessage, Reflection, Report, Thought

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
    return total


async def status(
    db: AsyncSession, redis: Redis | None, principal_id: uuid.UUID, now: datetime | None = None
) -> dict[str, Any]:
    """{"cap_usd", "spent_usd", "left_usd", "reached", "renews_on"}; cap 0 = no cap."""
    now = now or datetime.now(timezone.utc)
    cap = float(get_settings().ai_monthly_cap_usd)
    key = f"allowance:{principal_id}:{month_start(now):%Y%m}"
    cached = await redis.get(key) if redis is not None else None
    if cached is not None:
        spent = float(cached)
    else:
        spent = await month_spend(db, principal_id, now)
        if redis is not None:
            await redis.set(key, f"{spent:.6f}", ex=CACHE_SECONDS)
    return {
        "cap_usd": cap,
        "spent_usd": round(spent, 4),
        "left_usd": round(max(cap - spent, 0.0), 4) if cap > 0 else None,
        "reached": cap > 0 and spent >= cap,
        "renews_on": renews_on(now).date().isoformat(),
    }


async def reached(
    db: AsyncSession, redis: Redis | None, principal_id: uuid.UUID, now: datetime | None = None
) -> bool:
    if get_settings().ai_monthly_cap_usd <= 0:
        return False
    return bool((await status(db, redis, principal_id, now))["reached"])


def notice(state: dict[str, Any]) -> str:
    renew = datetime.fromisoformat(state["renews_on"]).strftime("%-d %B")
    return (
        f"You've used this month's AI allowance (${state['cap_usd']:g}), so I can't answer "
        f"with the AI model until it renews on {renew}. Your meetings, transcripts and other "
        "pages keep working. If you need more, ask your administrator, or add your own Claude "
        "key in Settings → AI model."
    )
