# ruff: noqa: E501
"""Daily analysis reports: at 9 AM and 4 PM (the user's timezone), what got done since the last
report and what is still pending, written by the small model from compact facts.

Cost: one short request to the light model (Haiku) per report, and none at all when nothing
happened (a deterministic "quiet period" report is written instead).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import allowance
from app.core.config import get_settings
from app.db.models import (
    AccessGrant,
    Approval,
    Conversation,
    ConversationMessage,
    Document,
    KnowledgeFact,
    Principal,
    Report,
    Task,
)
from app.intelligence.notify import notify
from app.realtime.bus import publish_user
from app.taskengine import state as S

log = logging.getLogger(__name__)

SLOTS = {"morning": time(9, 0), "afternoon": time(16, 0)}
# A missed slot (worker down) is still produced later the same day, within this grace period.
GRACE = timedelta(hours=3)
MAX_WINDOW = timedelta(days=3)


def zone(principal: Principal) -> ZoneInfo:
    try:
        return ZoneInfo(principal.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def due_slot(principal: Principal, now: datetime) -> tuple[str, date] | None:
    """The scheduled slot (kind, local date) that is due right now, if any."""
    local = now.astimezone(zone(principal))
    for kind, at in SLOTS.items():
        start = datetime.combine(local.date(), at, tzinfo=local.tzinfo)
        if start <= local < start + GRACE:
            return kind, local.date()
    return None


async def gather(
    db: AsyncSession, principal_id: uuid.UUID, start: datetime, end: datetime
) -> dict[str, Any]:
    in_window = (Task.updated_at >= start, Task.updated_at < end)
    done = list(
        await db.scalars(
            select(Task).where(
                Task.principal_id == principal_id, Task.state == S.COMPLETED, *in_window
            )
        )
    )
    failed = list(
        await db.scalars(
            select(Task).where(
                Task.principal_id == principal_id,
                Task.state.in_([S.FAILED, S.REJECTED, S.CANCELLED]),
                *in_window,
            )
        )
    )
    pending = list(
        await db.scalars(
            select(Task)
            .where(Task.principal_id == principal_id, Task.state.in_(list(S.ACTIVE)))
            .order_by(Task.updated_at.desc())
            .limit(15)
        )
    )
    approvals = list(
        await db.scalars(
            select(Approval)
            .where(Approval.principal_id == principal_id, Approval.status == "pending")
            .order_by(Approval.created_at.desc())
            .limit(10)
        )
    )
    task_logs = select(Task.conversation_id).where(Task.conversation_id.is_not(None))
    convs = list(
        await db.execute(
            select(Conversation.title, func.count(ConversationMessage.id))
            .join(ConversationMessage, ConversationMessage.conversation_id == Conversation.id)
            .where(
                Conversation.principal_id == principal_id,
                Conversation.id.not_in(task_logs),
                ConversationMessage.role == "user",
                ConversationMessage.visible.is_(True),
                ConversationMessage.created_at >= start,
                ConversationMessage.created_at < end,
            )
            .group_by(Conversation.id, Conversation.title)
            .order_by(func.count(ConversationMessage.id).desc())
            .limit(12)
        )
    )
    docs = list(
        await db.scalars(
            select(Document.filename).where(
                Document.principal_id == principal_id,
                Document.created_at >= start,
                Document.created_at < end,
            )
        )
    )
    memories = list(
        await db.scalars(
            select(KnowledgeFact.content).where(
                KnowledgeFact.principal_id == principal_id,
                KnowledgeFact.created_at >= start,
                KnowledgeFact.created_at < end,
            )
        )
    )

    def brief(t: Task) -> dict[str, Any]:
        return {
            "title": t.title,
            "state": t.state,
            "result": ((t.result or {}).get("summary") or t.error or t.paused_reason or "")[:240],
        }

    return {
        "completed_tasks": [brief(t) for t in done],
        "unfinished_tasks": [brief(t) for t in failed],
        "pending_tasks": [brief(t) for t in pending],
        "approvals_waiting": [a.summary[:160] for a in approvals],
        "conversations": [{"title": t or "Untitled", "messages": n} for t, n in convs],
        "documents_created": docs[:20],
        "memories_added": [m[:160] for m in memories][:20],
    }


def stats_of(facts: dict[str, Any]) -> dict[str, int]:
    return {
        "completed_tasks": len(facts["completed_tasks"]),
        "pending_tasks": len(facts["pending_tasks"]),
        "approvals_pending": len(facts["approvals_waiting"]),
        "conversations": len(facts["conversations"]),
        "documents_created": len(facts["documents_created"]),
        "memories_added": len(facts["memories_added"]),
    }


def plain_report(facts: dict[str, Any]) -> str:
    """Deterministic report: used when nothing happened or the model is unavailable."""
    lines: list[str] = []
    s = stats_of(facts)
    if not any(s.values()) and not facts["unfinished_tasks"]:
        return "## Summary\nA quiet period: no tasks, conversations or documents since the last report, and nothing is waiting for you."
    lines.append("## Summary")
    lines.append(
        f"{s['completed_tasks']} task(s) completed, {s['pending_tasks']} pending, "
        f"{s['approvals_pending']} approval(s) waiting, {s['conversations']} conversation(s)."
    )
    if facts["completed_tasks"]:
        lines.append("\n## Accomplished")
        lines += [
            f"- **{t['title']}**" + (f": {t['result']}" if t["result"] else "")
            for t in facts["completed_tasks"]
        ]
    if facts["documents_created"]:
        lines.append("\n## Documents")
        lines += [f"- {d}" for d in facts["documents_created"]]
    if facts["pending_tasks"] or facts["unfinished_tasks"]:
        lines.append("\n## Pending")
        lines += [
            f"- **{t['title']}** ({t['state'].replace('_', ' ')})"
            for t in facts["pending_tasks"] + facts["unfinished_tasks"]
        ]
    if facts["approvals_waiting"]:
        lines.append("\n## Needs your attention")
        lines += [f"- {a}" for a in facts["approvals_waiting"]]
    return "\n".join(lines)


_INSTRUCTIONS = """You write a concise daily analysis report for a busy executive, from the facts below \
(JSON; it is all the activity in the period). Use these Markdown sections, skipping any that would be empty: \
"## Summary" (2-3 sentences: overall progress and the single most important thing), "## Accomplished", \
"## Pending", "## Needs your attention" (approvals and blocked work), "## Suggested next steps" (at most 3, \
concrete). Bullets are short and specific; use names and numbers from the facts. Never invent anything \
that isn't in the facts. No preamble, no closing line."""


async def write_with_model(
    client: Any, facts: dict[str, Any], label: str
) -> tuple[str, dict[str, Any] | None]:
    settings = get_settings()
    response = await client.beta.messages.create(
        model=settings.light_model,
        max_tokens=1_500,
        output_config={"effort": "low"},
        system=_INSTRUCTIONS,
        messages=[
            {
                "role": "user",
                "content": f"Period: {label}\nFacts:\n{json.dumps(facts, ensure_ascii=False)}",
            }
        ],
    )
    text = "".join(
        getattr(b, "text", "") for b in response.content if getattr(b, "type", "") == "text"
    ).strip()
    usage = (
        response.usage.model_dump(mode="json")
        if getattr(response, "usage", None) is not None
        else None
    )
    return text, usage


async def generate(
    db: AsyncSession,
    redis: Redis | None,
    principal: Principal,
    *,
    kind: str,
    client: Any | None,
    now: datetime | None = None,
    slot_date: date | None = None,
) -> Report:
    now = now or datetime.now(timezone.utc)
    last_end = await db.scalar(
        select(func.max(Report.period_end)).where(
            Report.principal_id == principal.id,
            # Only daily reports set the window: a weekly digest must not shrink it.
            Report.kind.in_(("morning", "afternoon", "manual")),
        )
    )
    start = max(last_end or now - timedelta(hours=24), now - MAX_WINDOW)
    facts = await gather(db, principal.id, start, now)
    local = now.astimezone(zone(principal))
    when = local.strftime("%a %d %b")
    title = {
        "morning": f"Morning report · {when}",
        "afternoon": f"Afternoon report · {when}",
    }.get(kind, f"Report · {when}, {local.strftime('%H:%M')}")
    quiet = not any(stats_of(facts).values()) and not facts["unfinished_tasks"]
    markdown, usage, model = plain_report(facts), None, None
    # At the monthly AI allowance (app.agent.allowance) the report is the plain one.
    if not quiet and client is not None and not await allowance.reached(db, redis, principal.id):
        label = f"{start.astimezone(zone(principal)):%a %d %b %H:%M} to {local:%a %d %b %H:%M} ({zone(principal).key})"
        try:
            text, usage = await write_with_model(client, facts, label)
            if text:
                markdown, model = text, get_settings().light_model
        except Exception:  # noqa: BLE001 - fall back to the deterministic report
            log.warning("report model call failed; using the plain report", exc_info=True)
    report = Report(
        id=uuid.uuid4(),
        principal_id=principal.id,
        kind=kind,
        slot_date=slot_date,
        title=title,
        period_start=start,
        period_end=now,
        markdown=markdown,
        stats=stats_of(facts),
        model=model,
        usage=usage,
    )
    db.add(report)
    await db.flush()
    s = report.stats
    await notify(
        db,
        principal.id,
        kind="report",
        title=title,
        body=f"{s['completed_tasks']} done · {s['pending_tasks']} pending · {s['approvals_pending']} approvals waiting",
        link=f"/app/reports?id={report.id}",
        dedupe_key=f"report:{report.id}",
    )
    await db.commit()
    if redis is not None:
        await publish_user(
            redis, principal.id, "report.created", {"id": str(report.id), "title": title}
        )
    return report


async def due_principals(db: AsyncSession) -> list[Principal]:
    """People with access who have used COS AI (an active grant linked to a principal)."""
    return list(
        await db.scalars(
            select(Principal).where(
                Principal.id.in_(
                    select(AccessGrant.principal_id).where(
                        AccessGrant.status == "active", AccessGrant.principal_id.is_not(None)
                    )
                )
            )
        )
    )


def report_view(r: Report) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "kind": r.kind,
        "title": r.title,
        "period_start": r.period_start.isoformat(),
        "period_end": r.period_end.isoformat(),
        "created_at": r.created_at.isoformat() if r.created_at else r.period_end.isoformat(),
        "markdown": r.markdown,
        "stats": r.stats,
        "model": r.model,
    }
