"""Meetings: upcoming (with prep packs) and past (with transcripts and digests)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep
from app.db.models import Meeting, Recording, SourceItem
from app.ingestion.embeddings import get_embedder
from app.memory.queries import SearchFilters, events_between, hybrid_search, people_by_ids
from app.recordings import service as recordings
from app.recordings.service import MEETING_SOURCES

router = APIRouter(prefix="/meetings", tags=["meetings"])


def _event_summary(e: SourceItem, m: Meeting | None, names: dict[uuid.UUID, Any]) -> dict[str, Any]:
    x = e.extra
    return {
        "id": str(e.id),
        # "calendar", or "adhoc_meeting" for a conversation recorded without a calendar event
        "source": e.source,
        "subject": e.subject,
        "start": e.occurred_at.isoformat(),
        "end": e.ends_at.isoformat() if e.ends_at else None,
        "is_cancelled": x.get("is_cancelled"),
        "is_online": bool(x.get("join_url")),
        "join_url": x.get("join_url"),
        "location": x.get("location"),
        "response": x.get("response"),
        "web_link": e.web_link,
        "attendees": [
            {"name": p.display_name, "email": p.emails[0] if p.emails else None}
            for pid in e.participant_person_ids
            if (p := names.get(pid))
        ],
        "transcript_status": m.transcript_status if m else None,
        "has_prep": bool(m and m.prep),
        "has_digest": bool(m and m.digest),
    }


@router.get("")
async def list_meetings(
    session: CurrentSession,
    db: DbDep,
    when: Literal["upcoming", "past"] = "upcoming",
    days: int = Query(default=7, ge=1, le=60),
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    start, end = (
        (now, now + timedelta(days=days))
        if when == "upcoming"
        else (now - timedelta(days=days), now)
    )
    events = await events_between(db, session.principal_uuid, start, end, sources=MEETING_SOURCES)
    if when == "past":
        events = [e for e in events if (e.ends_at or e.occurred_at) <= now]
        events.reverse()
    meetings = {
        m.calendar_item_id: m
        for m in await db.scalars(
            select(Meeting).where(Meeting.calendar_item_id.in_([e.id for e in events]))
        )
    }
    names = await people_by_ids(db, list({p for e in events for p in e.participant_person_ids}))
    return {"meetings": [_event_summary(e, meetings.get(e.id), names) for e in events]}


@router.get("/{item_id}")
async def meeting_detail(item_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    event = await db.scalar(
        select(SourceItem).where(
            SourceItem.id == item_id,
            SourceItem.principal_id == session.principal_uuid,
            SourceItem.source.in_(MEETING_SOURCES),
        )
    )
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event.id))
    names = await people_by_ids(db, list(event.participant_person_ids))
    transcripts = []
    if meeting and meeting.transcript_item_ids:
        for t in await db.scalars(
            select(SourceItem).where(SourceItem.id.in_(meeting.transcript_item_ids))
        ):
            transcripts.append(
                {
                    "id": str(t.id),
                    "subject": t.subject,
                    "excerpt": (t.body_text or "")[:2_000],
                    # Whole transcript for the meeting page (capped like the digest input).
                    "text": (t.body_text or "")[:200_000],
                    "recording_id": t.extra.get("recording_id"),
                }
            )
    recorded = []
    if meeting is not None:
        recorded = [
            recordings.view(r)
            for r in await db.scalars(
                select(Recording)
                .where(Recording.meeting_id == meeting.id, Recording.status != "deleted")
                .order_by(Recording.started_at)
            )
        ]
    related = []
    if event.subject:
        hits = await hybrid_search(
            db,
            session.principal_uuid,
            event.subject,
            embedder=get_embedder(),
            filters=SearchFilters(
                since=event.occurred_at - timedelta(days=60),
                sources=["mail", "teams_chat", "teams_channel"],
            ),
            limit=5,
        )
        related = [{**h.item.as_dict(), "snippet": h.snippet[:300]} for h in hits]
    return {
        **_event_summary(event, meeting, names),
        "body": (event.body_text or "")[:3_000],
        "prep": meeting.prep if meeting else None,
        "prep_generated_at": meeting.prep_generated_at.isoformat()
        if meeting and meeting.prep_generated_at
        else None,
        "digest": meeting.digest if meeting else None,
        "digest_generated_at": meeting.digest_generated_at.isoformat()
        if meeting and meeting.digest_generated_at
        else None,
        "transcripts": transcripts,
        "recordings": recorded,
        "related": related,
    }
