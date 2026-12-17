"""Sharing meeting reports with colleagues who were in the meeting (master plan phase 3).

Rules (the phase 3 gate: nobody sees a report from a meeting they weren't invited to):
- Only the meeting's owner shares, and only with the meeting's internal attendees.
- A grantee sees a read-only report: the digest, plus the transcript only if the owner chose
  to include it. Never the audio, the prep pack or the owner's follow-up email draft.
- The web app shows shared meetings in the recipient's own meetings calendar
  (/app/meetings/shared/<share id>); the old "Shared with me" pages redirect there.
- Revoking takes effect immediately. Every share, revoke and view is audited.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.api.deps import CurrentSession, DbDep
from app.api.v1.meetings import internal_attendees, meeting_event
from app.audit.writer import write_audit
from app.db.models import Meeting, MeetingShare, Person, Principal, SourceItem
from app.intelligence.notify import notify

router = APIRouter(tags=["shares"])


class ShareIn(BaseModel):
    # A subset of the internal attendees; default: all of them.
    emails: list[str] | None = Field(default=None, max_length=50)
    include_transcript: bool = False


def _share_view(share: MeetingShare) -> dict[str, Any]:
    return {
        "id": str(share.id),
        "email": share.grantee_email,
        "include_transcript": share.include_transcript,
        "created_at": share.created_at.isoformat() if share.created_at else None,
    }


async def _own_meeting(
    db: DbDep, session: CurrentSession, item_id: uuid.UUID
) -> tuple[SourceItem, Meeting, Principal]:
    event = await meeting_event(db, session.principal_uuid, item_id)
    meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event.id))
    if meeting is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "nothing to share yet for this meeting")
    principal = await db.get(Principal, session.principal_uuid)
    assert principal is not None
    return event, meeting, principal


@router.post("/meetings/{item_id}/shares", status_code=status.HTTP_201_CREATED)
async def share(
    item_id: uuid.UUID, body: ShareIn, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    event, meeting, principal = await _own_meeting(db, session, item_id)
    allowed = await internal_attendees(db, principal, event)
    active = {
        x.grantee_email
        for x in await db.scalars(
            select(MeetingShare).where(
                MeetingShare.meeting_id == meeting.id, MeetingShare.revoked_at.is_(None)
            )
        )
    }
    if body.emails is None:
        # "Share with everyone": only add attendees without an active share. Existing shares
        # keep their transcript setting, and shares the owner stopped stay stopped.
        emails = [
            e for e in allowed if e not in active and not await _was_revoked(db, meeting.id, e)
        ]
        listed = False
    else:
        wanted = {e.strip().lower() for e in body.emails}
        emails = [e for e in allowed if e in wanted]
        if wanted - set(emails):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "reports can only be shared with colleagues who attended the meeting",
            )
        listed = True
    if not emails:
        if body.emails is None and allowed:
            return {"shared_with": [], "shares": await _list(db, meeting.id)}
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "no colleagues attended this meeting"
        )
    for email in emails:
        stmt = insert(MeetingShare).values(
            id=uuid.uuid4(),
            meeting_id=meeting.id,
            owner_principal_id=principal.id,
            grantee_email=email,
            include_transcript=body.include_transcript,
        )
        # Only addresses the owner listed explicitly are changed (re-enabled, transcript set).
        stmt = (
            stmt.on_conflict_do_update(
                constraint="uq_meeting_shares_grantee",
                set_={"include_transcript": body.include_transcript, "revoked_at": None},
            )
            if listed
            else stmt.on_conflict_do_nothing(constraint="uq_meeting_shares_grantee")
        )
        await db.execute(stmt)
    await write_audit(
        db,
        action="meeting.shared",
        actor_type="user",
        actor_id=session.principal_id,
        principal_id=principal.id,
        target=str(meeting.id),
        details={"with": emails, "include_transcript": body.include_transcript},
    )
    grantees = list(
        await db.scalars(select(Principal).where(func.lower(Principal.email).in_(emails)))
    )
    share_ids = {
        email: sid
        for email, sid in await db.execute(
            select(MeetingShare.grantee_email, MeetingShare.id).where(
                MeetingShare.meeting_id == meeting.id, MeetingShare.grantee_email.in_(emails)
            )
        )
    }
    today = datetime.now(timezone.utc).date().isoformat()
    for g in grantees:
        sid = share_ids.get((g.email or "").lower())
        await notify(
            db,
            g.id,
            kind="meeting_shared",
            title=(
                f"{principal.display_name or principal.email} shared notes: "
                f"{event.subject or 'meeting'}"
            ),
            link=f"/app/meetings/shared/{sid}" if sid else "/app/meetings",
            dedupe_key=f"share:{meeting.id}:{g.id}:{today}",
        )
    await db.commit()
    return {"shared_with": emails, "shares": await _list(db, meeting.id)}


async def _was_revoked(db: DbDep, meeting_id: uuid.UUID, email: str) -> bool:
    return (
        await db.scalar(
            select(MeetingShare.id).where(
                MeetingShare.meeting_id == meeting_id,
                MeetingShare.grantee_email == email,
                MeetingShare.revoked_at.is_not(None),
            )
        )
    ) is not None


async def _still_attendee(db: DbDep, share: MeetingShare, event: SourceItem) -> bool:
    """Attendance is re-checked on every view: someone removed from the meeting loses access."""
    owner = await db.get(Principal, share.owner_principal_id)
    return owner is not None and share.grantee_email in await internal_attendees(db, owner, event)


async def _list(db: DbDep, meeting_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(MeetingShare)
        .where(MeetingShare.meeting_id == meeting_id, MeetingShare.revoked_at.is_(None))
        .order_by(MeetingShare.grantee_email)
    )
    return [_share_view(s) for s in rows]


@router.get("/meetings/{item_id}/shares")
async def list_shares(item_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    event = await meeting_event(db, session.principal_uuid, item_id)
    meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event.id))
    principal = await db.get(Principal, session.principal_uuid)
    assert principal is not None
    return {
        "shares": await _list(db, meeting.id) if meeting else [],
        "can_share_with": await internal_attendees(db, principal, event),
    }


@router.delete("/meetings/{item_id}/shares/{share_id}")
async def revoke(
    item_id: uuid.UUID, share_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    event, meeting, principal = await _own_meeting(db, session, item_id)
    s = await db.get(MeetingShare, share_id)
    if s is None or s.meeting_id != meeting.id or s.owner_principal_id != principal.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if s.revoked_at is None:
        s.revoked_at = datetime.now(timezone.utc)
        await write_audit(
            db,
            action="meeting.share_revoked",
            actor_type="user",
            actor_id=session.principal_id,
            principal_id=principal.id,
            target=str(meeting.id),
            details={"email": s.grantee_email},
        )
        await db.commit()
    return {"revoked": True}


# --- recipient -------------------------------------------------------------------------------


async def _my_email(db: DbDep, session: CurrentSession) -> str:
    me = await db.get(Principal, session.principal_uuid)
    if me is None or not me.email:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return me.email.lower()


MAX_RANGE = timedelta(days=62)


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


@router.get("/shared")
async def shared_with_me(
    session: CurrentSession,
    db: DbDep,
    start: datetime | None = Query(default=None, description="With `end`: meetings in a range"),
    end: datetime | None = None,
) -> dict[str, Any]:
    """Meeting reports shared with me, newest first; with `start` and `end`, only meetings
    overlapping that range (the meetings calendar)."""
    email = await _my_email(db, session)
    query = (
        select(MeetingShare, Meeting, SourceItem, Principal)
        .join(Meeting, Meeting.id == MeetingShare.meeting_id)
        .join(SourceItem, SourceItem.id == Meeting.calendar_item_id)
        .join(Principal, Principal.id == MeetingShare.owner_principal_id)
        .where(MeetingShare.grantee_email == email, MeetingShare.revoked_at.is_(None))
    )
    if start is not None or end is not None:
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
        query = query.where(
            SourceItem.occurred_at < end,
            func.coalesce(SourceItem.ends_at, SourceItem.occurred_at) > start,
        )
    rows = await db.execute(query.order_by(SourceItem.occurred_at.desc()).limit(200))
    shared = []
    for s, m, e, o in rows:
        if not await _still_attendee(db, s, e):
            continue
        shared.append(
            {
                "id": str(s.id),
                "subject": e.subject,
                "start": e.occurred_at.isoformat(),
                "end": e.ends_at.isoformat() if e.ends_at else None,
                "owner": o.display_name or o.email,
                "has_digest": bool(m.digest),
                "include_transcript": s.include_transcript,
            }
        )
    return {"shared": shared}


@router.get("/shared/{share_id}")
async def shared_report(share_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    email = await _my_email(db, session)
    s = await db.get(MeetingShare, share_id)
    if s is None or s.grantee_email != email or s.revoked_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    meeting = await db.get(Meeting, s.meeting_id)
    assert meeting is not None
    event = await db.get(SourceItem, meeting.calendar_item_id)
    owner = await db.get(Principal, s.owner_principal_id)
    assert event is not None and owner is not None
    if not await _still_attendee(db, s, event):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    people = list(
        await db.scalars(select(Person).where(Person.id.in_(event.participant_person_ids)))
    )
    digest = {k: v for k, v in (meeting.digest or {}).items() if k != "follow_up_email"} or None
    transcripts: list[dict[str, Any]] = []
    if s.include_transcript and meeting.transcript_item_ids:
        for t in await db.scalars(
            select(SourceItem)
            .where(SourceItem.id.in_(meeting.transcript_item_ids), SourceItem.is_deleted.is_(False))
            .order_by(SourceItem.occurred_at)
        ):
            transcripts.append({"id": str(t.id), "text": (t.body_text or "")[:200_000]})
    await write_audit(
        db,
        action="meeting.share_viewed",
        actor_type="user",
        actor_id=session.principal_id,
        principal_id=owner.id,
        target=str(meeting.id),
        details={"share_id": str(s.id)},
    )
    await db.commit()
    return {
        "id": str(s.id),
        "subject": event.subject,
        "start": event.occurred_at.isoformat(),
        "end": event.ends_at.isoformat() if event.ends_at else None,
        "owner": owner.display_name or owner.email,
        "attendees": [p.display_name or (p.emails[0] if p.emails else None) for p in people],
        "digest": digest,
        "transcripts": transcripts,
    }
