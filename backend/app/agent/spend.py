"""AI spend, row by row, for the admin console (usage history, overview, budget).

Kinds: "chat" (assistant replies), "reports", "background" (the background assistant's thoughts
and reflections, which record only their cost) and "meetings" (meeting notes, cost kept with the
digest from 2026-12-18). `org_key` says whether it was paid with the organisation's Claude key
(chat with a person's own key or a model endpoint was not).

Usage outlives what it was spent on (2026-12-21): deleting a chat, or dropping a recording's
meeting notes, first copies their totals into ai_usage_kept (`keep`), which is counted here and
in the monthly limits. Before that, deleting chats lowered usage and limits.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.allowance import NOT_ORG
from app.agent.pricing import cost
from app.db.models import (
    Conversation,
    ConversationMessage,
    Meeting,
    Reflection,
    Report,
    Thought,
    UsageKept,
)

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
    replies: int = 0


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


def chat_spend(
    principal_id: uuid.UUID, meta: dict[str, Any] | None, created: datetime
) -> Spend | None:
    """The cost of one assistant chat message, or None when it has none."""
    meta = meta or {}
    if meta.get("kind") == "notice" or not meta.get("usage"):
        return None
    tin, tout = _tokens(meta.get("usage"))
    return Spend(
        principal_id,
        "chat",
        meta.get("model"),
        _day(created),
        cost(meta.get("model"), meta.get("usage")),
        tin,
        tout,
        meta.get("provider") not in NOT_ORG,
        1 if meta.get("text") else 0,
    )


def meeting_spend(principal_id: uuid.UUID, digest: Any, created: datetime | None) -> Spend | None:
    """The cost of a meeting's notes (digest), or None when it has none."""
    if not isinstance(digest, dict) or not digest.get("usage") or created is None:
        return None
    tin, tout = _tokens(digest["usage"])
    model = digest.get("model")
    return Spend(
        principal_id,
        "meetings",
        model,
        _day(created),
        cost(model, digest["usage"]),
        tin,
        tout,
        True,
    )


async def keep(db: AsyncSession, rows: Iterable[Spend | None], source: str) -> float:
    """Keep these costs (one row per person, kind, model, day and key) before what they were
    spent on is deleted. Returns the USD kept. The caller commits."""
    groups: dict[tuple[uuid.UUID, str, str | None, date, bool], list[Spend]] = defaultdict(list)
    for r in rows:
        if r is not None and (r.cost_usd or r.input_tokens or r.output_tokens):
            groups[(r.principal_id, r.kind, r.model, r.day, r.org_key)].append(r)
    total = 0.0
    for (pid, kind, model, day, org_key), items in groups.items():
        usd = sum(i.cost_usd for i in items)
        total += usd
        db.add(
            UsageKept(
                principal_id=pid,
                kind=kind,
                model=model,
                day=day,
                cost_usd=Decimal(str(round(usd, 6))),
                input_tokens=sum(i.input_tokens for i in items),
                output_tokens=sum(i.output_tokens for i in items),
                org_key=org_key,
                replies=sum(i.replies for i in items),
                source=source,
            )
        )
    return total


async def keep_conversations(
    db: AsyncSession, conversation_ids: list[uuid.UUID], source: str
) -> float:
    """Keep the chat cost of these conversations before they are deleted."""
    if not conversation_ids:
        return 0.0
    rows = await db.execute(
        select(Conversation.principal_id, ConversationMessage.meta, ConversationMessage.created_at)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .where(
            ConversationMessage.conversation_id.in_(conversation_ids),
            ConversationMessage.role == "assistant",
        )
    )
    return await keep(db, (chat_spend(pid, meta, created) for pid, meta, created in rows), source)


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
        row = chat_spend(pid, meta, created)
        if row is not None:
            out.append(row)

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
        row = meeting_spend(pid, digest, created)
        if row is not None:
            out.append(row)

    kept = select(UsageKept).where(UsageKept.day >= _day(start), UsageKept.day < _day(end))
    if principal_id is not None:
        kept = kept.where(UsageKept.principal_id == principal_id)
    for k in await db.scalars(kept):
        out.append(
            Spend(
                k.principal_id,
                k.kind,
                k.model,
                k.day,
                float(k.cost_usd),
                k.input_tokens,
                k.output_tokens,
                k.org_key,
                k.replies,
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
