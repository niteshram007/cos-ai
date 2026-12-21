"""AI spend, row by row, for the admin console (usage history, overview, budget).

Kinds: "chat" (assistant replies), "reports", "background" (the background assistant's thoughts
and reflections, which record only their cost) and "meetings" (meeting notes, cost kept with the
digest from 2026-12-18). `org_key` says whether it was paid with the organisation's Claude key
(chat with a person's own key or a model endpoint was not).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.allowance import NOT_ORG
from app.agent.pricing import cost
from app.db.models import Conversation, ConversationMessage, Meeting, Reflection, Report, Thought

KINDS = ("chat", "meetings", "reports", "background")


@dataclass
class Spend:
    principal_id: uuid.UUID
    kind: str
    model: str | None
    day: date
    cost_usd: float
    input_tokens: int
    output_tokens: int
    org_key: bool
    reply: bool = False


def _tokens(usage: dict[str, Any] | None) -> tuple[int, int]:
    usage = usage or {}
    return (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0),
        int(usage.get("output_tokens") or 0),
    )


def _day(ts: datetime) -> date:
    return ts.astimezone(timezone.utc).date()


async def spend_rows(
    db: AsyncSession, start: datetime, end: datetime, principal_id: uuid.UUID | None = None
) -> list[Spend]:
    out: list[Spend] = []

    chat = (
        select(Conversation.principal_id, ConversationMessage.meta, ConversationMessage.created_at)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .where(
            ConversationMessage.role == "assistant",
            ConversationMessage.created_at >= start,
            ConversationMessage.created_at < end,
        )
    )
    if principal_id is not None:
        chat = chat.where(Conversation.principal_id == principal_id)
    for pid, meta, created in await db.execute(chat):
        meta = meta or {}
        if meta.get("kind") == "notice" or not meta.get("usage"):
            continue
        tin, tout = _tokens(meta.get("usage"))
        out.append(
            Spend(
                pid,
                "chat",
                meta.get("model"),
                _day(created),
                cost(meta.get("model"), meta.get("usage")),
                tin,
                tout,
                meta.get("provider") not in NOT_ORG,
                bool(meta.get("text")),
            )
        )

    reports = select(Report.principal_id, Report.model, Report.usage, Report.created_at).where(
        Report.created_at >= start, Report.created_at < end
    )
    if principal_id is not None:
        reports = reports.where(Report.principal_id == principal_id)
    for pid, model, usage, created in await db.execute(reports):
        if not usage:
            continue
        tin, tout = _tokens(usage)
        out.append(Spend(pid, "reports", model, _day(created), cost(model, usage), tin, tout, True))

    for table in (Thought, Reflection):
        q = select(table.principal_id, table.cost_usd, table.created_at).where(
            table.created_at >= start, table.created_at < end
        )
        if principal_id is not None:
            q = q.where(table.principal_id == principal_id)
        for pid, spent, created in await db.execute(q):
            if spent:
                out.append(Spend(pid, "background", None, _day(created), float(spent), 0, 0, True))

    meetings = select(Meeting.principal_id, Meeting.digest, Meeting.digest_generated_at).where(
        Meeting.digest_generated_at >= start, Meeting.digest_generated_at < end
    )
    if principal_id is not None:
        meetings = meetings.where(Meeting.principal_id == principal_id)
    for pid, digest, created in await db.execute(meetings):
        if not isinstance(digest, dict) or not digest.get("usage"):
            continue
        tin, tout = _tokens(digest["usage"])
        model = digest.get("model")
        out.append(
            Spend(
                pid, "meetings", model, _day(created), cost(model, digest["usage"]), tin, tout, True
            )
        )
    return out


def month_bounds(month: str | None, now: datetime | None = None) -> tuple[datetime, datetime]:
    """[first day, first day of next month) in UTC for "YYYY-MM" (default: this month)."""
    now = now or datetime.now(timezone.utc)
    if month:
        year, mon = (int(x) for x in month.split("-", 1))
        start = datetime(year, mon, 1, tzinfo=timezone.utc)
    else:
        start = now.astimezone(timezone.utc).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    return start, end


def previous_month(start: datetime) -> datetime:
    return (
        start.replace(year=start.year - 1, month=12)
        if start.month == 1
        else start.replace(month=start.month - 1)
    )


def summarise(rows: list[Spend]) -> dict[str, Any]:
    """Totals, parts by kind, daily series and by-model breakdown."""
    parts = {k: 0.0 for k in KINDS}
    daily: dict[str, float] = defaultdict(float)
    models: dict[str, dict[str, float]] = defaultdict(
        lambda: {"cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0}
    )
    total = org = 0.0
    tin = tout = 0
    for r in rows:
        parts[r.kind] += r.cost_usd
        daily[r.day.isoformat()] += r.cost_usd
        m = models[r.model or ("background assistant" if r.kind == "background" else "unknown")]
        m["cost_usd"] += r.cost_usd
        m["input_tokens"] += r.input_tokens
        m["output_tokens"] += r.output_tokens
        total += r.cost_usd
        org += r.cost_usd if r.org_key else 0.0
        tin += r.input_tokens
        tout += r.output_tokens
    return {
        "cost_usd": round(total, 4),
        "org_key_cost_usd": round(org, 4),
        "input_tokens": tin,
        "output_tokens": tout,
        "parts": {k: round(v, 4) for k, v in parts.items()},
        "daily": [{"day": d, "cost_usd": round(v, 4)} for d, v in sorted(daily.items())],
        "by_model": sorted(
            (
                {
                    "model": k,
                    "cost_usd": round(v["cost_usd"], 4),
                    "input_tokens": int(v["input_tokens"]),
                    "output_tokens": int(v["output_tokens"]),
                }
                for k, v in models.items()
            ),
            key=lambda x: -x["cost_usd"],
        ),
    }
