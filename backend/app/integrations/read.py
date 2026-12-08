"""Read-only views shared by the external API and the MCP server. They only ever return the
token owner's own data, and never audio, prep packs or draft emails. Text leaves the server for
third-party tools, so secrets are redacted as they are before any model call."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redaction import redact_secrets
from app.db.models import Commitment, Meeting, Principal, SourceItem
from app.ingestion.embeddings import get_embedder
from app.memory.queries import SearchFilters, app_link, events_between, hybrid_search
from app.recordings.service import MEETING_SOURCES


async def list_meetings(
    db: AsyncSession, principal: Principal, days: int = 14
) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    days = max(1, min(days, 90))
    events = [
        e
        for e in await events_between(
            db, principal.id, now - timedelta(days=days), now, sources=MEETING_SOURCES
        )
        if (e.ends_at or e.occurred_at) <= now
    ]
    meetings = {
        m.calendar_item_id: m
        for m in await db.scalars(
            select(Meeting).where(Meeting.calendar_item_id.in_([e.id for e in events]))
        )
    }
    out = []
    for e in reversed(events):
        m = meetings.get(e.id)
        out.append(
            {
                "id": str(e.id),
                "subject": e.subject,
                "start": e.occurred_at.isoformat(),
                "end": e.ends_at.isoformat() if e.ends_at else None,
                "has_notes": bool(m and m.digest),
                "summary": (m.digest or {}).get("summary") if m else None,
            }
        )
    return out


async def get_meeting(
    db: AsyncSession, principal: Principal, meeting_id: uuid.UUID, *, transcripts: bool
) -> dict[str, Any] | None:
    event = await db.scalar(
        select(SourceItem).where(
            SourceItem.id == meeting_id,
            SourceItem.principal_id == principal.id,
            SourceItem.source.in_(MEETING_SOURCES),
        )
    )
    if event is None:
        return None
    m = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event.id))
    digest = {k: v for k, v in ((m.digest if m else None) or {}).items() if k != "follow_up_email"}
    out: dict[str, Any] = {
        "id": str(event.id),
        "subject": event.subject,
        "start": event.occurred_at.isoformat(),
        "end": event.ends_at.isoformat() if event.ends_at else None,
        "notes": digest or None,
    }
    if transcripts and m and m.transcript_item_ids:
        out["transcripts"] = [
            redact_secrets((t.body_text or "")[:200_000])
            for t in await db.scalars(
                select(SourceItem).where(
                    SourceItem.id.in_(m.transcript_item_ids), SourceItem.is_deleted.is_(False)
                )
            )
        ]
    return out


async def list_commitments(
    db: AsyncSession, principal: Principal, status: str = "open"
) -> list[dict[str, Any]]:
    stmt = select(Commitment).where(Commitment.principal_id == principal.id)
    if status in ("open", "done", "dropped"):
        stmt = stmt.where(Commitment.status == status)
    rows = await db.scalars(stmt.order_by(Commitment.due_date.asc().nulls_last()).limit(200))
    return [
        {
            "id": str(c.id),
            "direction": c.direction,
            "counterparty": c.counterparty_name,
            "description": c.description,
            "due_date": c.due_date.isoformat() if c.due_date else None,
            "status": c.status,
        }
        for c in rows
    ]


# Without the "transcripts" scope, search must not reach transcript text either.
NON_TRANSCRIPT_SOURCES = [
    "mail",
    "calendar",
    "teams_chat",
    "teams_channel",
    "call",
    "adhoc_meeting",
]


async def search(
    db: AsyncSession,
    principal: Principal,
    query: str,
    limit: int = 10,
    *,
    transcripts: bool = False,
) -> list[dict[str, Any]]:
    filters = SearchFilters() if transcripts else SearchFilters(sources=NON_TRANSCRIPT_SOURCES)
    hits = await hybrid_search(
        db,
        principal.id,
        query[:500],
        embedder=get_embedder(),
        filters=filters,
        limit=max(1, min(limit, 25)),
    )
    return [
        {
            "id": str(h.item.id),
            "source": h.item.source,
            "subject": h.item.subject,
            "when": h.item.occurred_at.isoformat(),
            "snippet": redact_secrets(h.snippet[:500]),
            "link": app_link(h.item.source, h.item.id, h.item.extra, h.snippet),
        }
        for h in hits
    ]
