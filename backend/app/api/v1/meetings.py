"""Meetings: upcoming (with prep packs) and past (with transcripts and digests)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.actions.policy import PolicyInput, evaluate, internal_domains
from app.actions.service import propose
from app.api.deps import CurrentSession, DbDep
from app.db.models import Meeting, Person, Principal, Recording, SourceItem
from app.ingestion.embeddings import get_embedder
from app.intelligence.analytics import analyse
from app.memory.queries import SearchFilters, events_between, hybrid_search, people_by_ids
from app.recordings import service as recordings
from app.recordings.service import MEETING_SOURCES

router = APIRouter(prefix="/meetings", tags=["meetings"])


def _attendees(e: SourceItem, names: dict[uuid.UUID, Any]) -> list[dict[str, Any]]:
    """Attendees with their reply to the invitation (Outlook's "accepted", "tentativelyAccepted",
    "declined", "none"...) and which one organised the meeting."""
    responses = (e.extra or {}).get("attendee_responses") or {}
    out = []
    for pid in e.participant_person_ids:
        p = names.get(pid)
        if p is None:
            continue
        email = p.emails[0] if p.emails else None
        out.append(
            {
                "name": p.display_name,
                "email": email,
                "response": responses.get(email.lower()) if email else None,
                "is_organizer": pid == e.author_person_id,
            }
        )
    # Organizer first, then everyone else in name order.
    out.sort(key=lambda a: (not a["is_organizer"], (a["name"] or a["email"] or "").lower()))
    return out


def _event_summary(e: SourceItem, m: Meeting | None, names: dict[uuid.UUID, Any]) -> dict[str, Any]:
    x = e.extra or {}
    attendees = _attendees(e, names)
    organizer = next((a for a in attendees if a["is_organizer"]), None)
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
        "is_all_day": bool(x.get("is_all_day")),
        "show_as": x.get("show_as"),
        "organizer": {"name": organizer["name"], "email": organizer["email"]}
        if organizer
        else None,
        "attendees": attendees,
        "transcript_status": m.transcript_status if m else None,
        "has_prep": bool(m and m.prep),
        "has_digest": bool(m and m.digest),
    }


# The calendar asks for a week (or a month on wide screens); anything longer is refused.
MAX_RANGE = timedelta(days=62)


def _aware(d: datetime) -> datetime:
    """A date-time without an offset is taken as UTC."""
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


@router.get("")
async def list_meetings(
    session: CurrentSession,
    db: DbDep,
    when: Literal["upcoming", "past"] = "upcoming",
    days: int = Query(default=7, ge=1, le=60),
    start: datetime | None = Query(default=None, description="With `end`: meetings in a range"),
    end: datetime | None = None,
) -> dict[str, Any]:
    """Upcoming or past meetings for the next/last `days` days, or, with `start` and `end`
    (ISO 8601 with a UTC offset), every meeting overlapping that range in time order (the
    calendar view; `when` and `days` are then ignored)."""
    now = datetime.now(timezone.utc)
    ranged = start is not None or end is not None
    if ranged:
        if start is None or end is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "give both start and end, or neither"
            )
        start, end = _aware(start), _aware(end)
        if end <= start or end - start > MAX_RANGE:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"end must be after start, at most {MAX_RANGE.days} days later",
            )
    else:
        start, end = (
            (now, now + timedelta(days=days))
            if when == "upcoming"
            else (now - timedelta(days=days), now)
        )
    events = await events_between(db, session.principal_uuid, start, end, sources=MEETING_SOURCES)
    if not ranged and when == "past":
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
            select(SourceItem).where(
                SourceItem.id.in_(meeting.transcript_item_ids), SourceItem.is_deleted.is_(False)
            )
        ):
            transcripts.append(
                {
                    "id": str(t.id),
                    "subject": t.subject,
                    "excerpt": (t.body_text or "")[:2_000],
                    # Whole transcript for the meeting page (capped like the digest input).
                    "text": (t.body_text or "")[:200_000],
                    "recording_id": t.extra.get("recording_id"),
                    # Uploads: "pending" while the accurate pass runs, then "done" / "failed".
                    "accuracy": t.extra.get("stt_refine"),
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
    # Meeting analytics + private coach: only for the owner, only when they opted in.
    principal = await db.get(Principal, session.principal_uuid)
    prefs = (principal.preferences if principal else None) or {}
    analytics = None
    if prefs.get("meeting_analytics") and transcripts:
        first = next((r for r in recorded if r.get("started_at")), None)
        total = sum(r["duration_seconds"] or 0 for r in recorded) or (
            (event.ends_at - event.occurred_at).total_seconds() if event.ends_at else None
        )
        # One transcript: each has its own timeline (and a Teams transcript plus a desktop
        # recording of the same call would count everything twice). Prefer the recording.
        chosen = next((t for t in transcripts if t.get("recording_id")), None) or max(
            transcripts, key=lambda t: len(t["text"])
        )
        analytics = analyse(
            chosen["text"],
            total_seconds=total,
            me=(principal.display_name or principal.email) if principal else None,
            attendees=len(event.participant_person_ids),
            hourly_cost=prefs.get("meeting_hourly_cost") or None,
            scheduled_start=event.occurred_at if event.source == "calendar" else None,
            actual_start=datetime.fromisoformat(first["started_at"]) if first else None,
        )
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
        "analytics": analytics,
        "analytics_enabled": bool(prefs.get("meeting_analytics")),
        "related": related,
    }


class RecapIn(BaseModel):
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, min_length=1, max_length=20_000)
    # A subset of the internal attendees; default: all of them.
    to: list[str] | None = Field(default=None, max_length=20)


async def internal_attendees(db: Any, principal: Principal, event: SourceItem) -> list[str]:
    """Email addresses of the meeting's attendees from the organisation, excluding the owner."""
    domains, own = internal_domains(principal), (principal.email or "").lower()
    out: list[str] = []
    for p in await db.scalars(select(Person).where(Person.id.in_(event.participant_person_ids))):
        for address in (p.emails or [])[:1]:
            a = address.lower()
            if a != own and a.rsplit("@", 1)[-1] in domains and a not in out:
                out.append(a)
    return out


async def meeting_event(db: Any, principal_id: uuid.UUID, item_id: uuid.UUID) -> SourceItem:
    event = await db.scalar(
        select(SourceItem).where(
            SourceItem.id == item_id,
            SourceItem.principal_id == principal_id,
            SourceItem.source.in_(MEETING_SOURCES),
        )
    )
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return event


async def queue_recap(
    db: Any,
    principal: Principal,
    event: SourceItem,
    meeting: Meeting | None,
    *,
    subject: str | None = None,
    body: str | None = None,
    to: list[str] | None = None,
) -> tuple[Any, list[str], list[str]]:
    """Queue the digest's follow-up email to internal attendees for approval."""
    digest = (meeting.digest if meeting else None) or {}
    email = digest.get("follow_up_email") or {}
    if not email.get("body"):
        raise HTTPException(status.HTTP_409_CONFLICT, "the meeting has no digest yet")
    internal = await internal_attendees(db, principal, event)
    recipients = internal
    if to is not None:
        wanted = {t.strip().lower() for t in to}
        recipients = [a for a in internal if a in wanted]
    if not recipients:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "no internal attendees to send to"
        )
    payload = {
        "to": recipients,
        "cc": [],
        "subject": (subject or email.get("subject") or f"Recap: {event.subject or 'meeting'}")[
            :300
        ],
        "body": body or email["body"],
        "reply_to_id": None,
    }
    decision = await evaluate(
        db,
        principal,
        PolicyInput(
            tool="send_email", risk_level="act", recipients=recipients, related_item_ids=[event.id]
        ),
    )
    if decision.verdict == "deny":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, decision.reason)
    approval = await propose(
        db,
        principal,
        tool="send_email",
        payload=payload,
        summary=f"Meeting recap to {', '.join(recipients)}: {payload['subject']}",
        rationale=f"Recap of {event.subject or 'the meeting'}, requested from the meeting page.",
        warnings=decision.warnings,
        source_item_ids=[event.id],
        conversation_id=None,
    )
    return approval, recipients, decision.warnings


@router.post("/{item_id}/recap", status_code=status.HTTP_201_CREATED)
async def propose_recap(
    item_id: uuid.UUID, body: RecapIn, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    """Queue the digest's follow-up email to the meeting's internal attendees for approval.
    It is never sent directly, and never to external attendees from this button."""
    event = await meeting_event(db, session.principal_uuid, item_id)
    meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event.id))
    principal = await db.get(Principal, session.principal_uuid)
    assert principal is not None
    approval, recipients, warnings = await queue_recap(
        db, principal, event, meeting, subject=body.subject, body=body.body, to=body.to
    )
    await db.commit()
    return {"approval_id": str(approval.id), "to": recipients, "warnings": warnings}


class FollowThroughIn(BaseModel):
    recap: bool = True
    next_meeting: bool = True
    # Local "YYYY-MM-DDTHH:MM"; default: same weekday and time next week, same length.
    start: str | None = Field(default=None, max_length=16)
    end: str | None = Field(default=None, max_length=16)


@router.post("/{item_id}/follow-through", status_code=status.HTTP_201_CREATED)
async def follow_through(
    item_id: uuid.UUID, body: FollowThroughIn, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    """One click after a meeting: the recap email and the next session, both queued as
    approvals in one go. Returns what was queued and what couldn't be."""
    from app.intelligence.followthrough import FollowThroughError, propose_next_meeting

    event = await meeting_event(db, session.principal_uuid, item_id)
    meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event.id))
    principal = await db.get(Principal, session.principal_uuid)
    assert principal is not None
    queued: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    if body.recap:
        try:
            approval, recipients, _w = await queue_recap(db, principal, event, meeting)
            await db.commit()
            queued.append({"kind": "recap", "approval_id": str(approval.id), "to": recipients})
        except HTTPException as exc:  # raised before anything is written: nothing to undo
            skipped.append({"kind": "recap", "reason": str(exc.detail)})
    if body.next_meeting:
        try:
            approval = await propose_next_meeting(
                db, principal, event, start=body.start, end=body.end
            )
            queued.append(
                {
                    "kind": "next_meeting",
                    "approval_id": str(approval.id),
                    "start": approval.payload["start"],
                    "to": approval.payload["attendees"],
                }
            )
        except FollowThroughError as exc:
            await db.rollback()
            skipped.append({"kind": "next_meeting", "reason": exc.message})
    if not queued:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "; ".join(s["reason"] for s in skipped)
        )
    return {"queued": queued, "skipped": skipped}
