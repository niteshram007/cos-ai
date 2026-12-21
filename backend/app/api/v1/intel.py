"""Phase 3 APIs: inbox triage, commitments, decisions, daily brief, notifications, prep."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import aliased

from app.api.deps import CurrentSession, DbDep, RedisDep
from app.api.v1.chat import LLMDep
from app.audit.writer import write_audit
from app.db.models import (
    Brief,
    Commitment,
    Decision,
    ItemInsight,
    Meeting,
    Notification,
    Person,
    Principal,
    SourceItem,
)
from app.intelligence.brief import generate_brief
from app.intelligence.llm import LLMError
from app.intelligence.meetings import generate_prep

router = APIRouter(tags=["intelligence"])


async def _principal(db: DbDep, session: CurrentSession) -> Principal:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    return principal


# --- triage ----------------------------------------------------------------------
@router.get("/inbox/triage")
async def triage(
    session: CurrentSession, db: DbDep, days: int = Query(default=7, ge=1, le=30)
) -> dict[str, Any]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = await db.execute(
        select(SourceItem, ItemInsight, Person.display_name, Person.emails)
        .join(ItemInsight, ItemInsight.source_item_id == SourceItem.id)
        .outerjoin(Person, Person.id == SourceItem.author_person_id)
        .where(
            SourceItem.principal_id == session.principal_uuid,
            SourceItem.is_deleted.is_(False),
            SourceItem.occurred_at >= since,
            ItemInsight.handled.is_(False),
        )
        .order_by(ItemInsight.score.desc(), SourceItem.occurred_at.desc())
        .limit(200)
    )
    groups: dict[str, list[dict[str, Any]]] = {
        "needs_reply": [],
        "important": [],
        "fyi": [],
        "low": [],
    }
    for item, ins, name, emails in rows:
        entry = {
            "id": str(item.id),
            "source": item.source,
            "subject": item.subject,
            "from": name or (emails[0] if emails else None),
            "received": item.occurred_at.isoformat(),
            "summary": ins.summary,
            "score": ins.score,
            "priority": ins.priority,
            "category": ins.category,
            "risk_flags": ins.risk_flags,
            "web_link": item.web_link,
        }
        if ins.needs_reply:
            groups["needs_reply"].append(entry)
        elif ins.score >= 50:
            groups["important"].append(entry)
        elif ins.category in ("newsletter_or_automated",) or ins.priority == "low":
            groups["low"].append(entry)
        else:
            groups["fyi"].append(entry)
    return groups


@router.post("/inbox/{item_id}/handled")
async def mark_handled(item_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, bool]:
    result = await db.execute(
        update(ItemInsight)
        .where(
            ItemInsight.source_item_id == item_id,
            ItemInsight.principal_id == session.principal_uuid,
        )
        .values(handled=True)
    )
    await db.commit()
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return {"handled": True}


# --- commitments -------------------------------------------------------------------
def _iso(value: datetime | date | None) -> str | None:
    return value.isoformat() if value else None


def _commitment_dict(
    c: Commitment,
    person: Person | None,
    src: SourceItem | None,
    meeting_event: SourceItem | None = None,
) -> dict[str, Any]:
    emails = list(person.emails or []) if person else []
    return {
        "id": str(c.id),
        "direction": c.direction,
        "description": c.description,
        "counterparty": (person.display_name if person else None) or c.counterparty_name,
        "counterparty_email": emails[0] if emails else None,
        "due_date": _iso(c.due_date),
        "status": c.status,
        "origin": c.origin,
        "confidence": c.confidence,
        "user_edited": c.user_edited,
        "source": {
            "id": str(src.id),
            "subject": src.subject,
            "web_link": src.web_link,
            "source": src.source,
            "occurred_at": _iso(src.occurred_at),
        }
        if src
        else None,
        # The meeting it came from. `id` is the calendar item id the meeting page is keyed on.
        "meeting": {
            "id": str(meeting_event.id),
            "subject": meeting_event.subject,
            "starts_at": _iso(meeting_event.occurred_at),
        }
        if meeting_event
        else None,
        "created_at": c.created_at.isoformat(),
        "updated_at": _iso(c.updated_at),
        "completed_at": _iso(c.completed_at),
    }


def _commitments_query() -> Any:
    meeting_event = aliased(SourceItem)
    return (
        select(Commitment, Person, SourceItem, meeting_event)
        .outerjoin(Person, Person.id == Commitment.counterparty_person_id)
        .outerjoin(SourceItem, SourceItem.id == Commitment.source_item_id)
        .outerjoin(Meeting, Meeting.id == Commitment.meeting_id)
        .outerjoin(meeting_event, meeting_event.id == Meeting.calendar_item_id)
    )


@router.get("/commitments")
async def list_commitments(
    session: CurrentSession,
    db: DbDep,
    status_filter: Literal["open", "done", "dismissed", "all"] = Query(
        default="open", alias="status"
    ),
) -> dict[str, Any]:
    stmt = _commitments_query().where(Commitment.principal_id == session.principal_uuid)
    if status_filter != "all":
        stmt = stmt.where(Commitment.status == status_filter)
    rows = await db.execute(
        stmt.order_by(Commitment.due_date.asc().nulls_last(), Commitment.created_at.desc())
    )
    out: dict[str, list[dict[str, Any]]] = {"i_owe": [], "owed_to_me": []}
    for c, p, s, m in rows:
        out.setdefault(c.direction, []).append(_commitment_dict(c, p, s, m))
    return out


@router.get("/commitments/{commitment_id}")
async def get_commitment(
    commitment_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    row = (
        await db.execute(
            _commitments_query().where(
                Commitment.id == commitment_id,
                Commitment.principal_id == session.principal_uuid,
            )
        )
    ).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return _commitment_dict(*row)


class CommitmentIn(BaseModel):
    direction: Literal["i_owe", "owed_to_me"]
    description: str = Field(min_length=1, max_length=1000)
    counterparty_name: str | None = Field(default=None, max_length=256)
    due_date: date | None = None


@router.post("/commitments", status_code=status.HTTP_201_CREATED)
async def create_commitment(
    body: CommitmentIn, session: CurrentSession, db: DbDep
) -> dict[str, str]:
    c = Commitment(
        principal_id=session.principal_uuid,
        direction=body.direction,
        description=body.description,
        counterparty_name=body.counterparty_name,
        due_date=body.due_date,
        origin="manual",
        user_edited=True,
    )
    db.add(c)
    await db.commit()
    return {"id": str(c.id)}


class CommitmentPatch(BaseModel):
    status: Literal["open", "done", "dismissed"] | None = None
    description: str | None = Field(default=None, min_length=1, max_length=1000)
    due_date: date | None = None


@router.patch("/commitments/{commitment_id}")
async def update_commitment(
    commitment_id: uuid.UUID, body: CommitmentPatch, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    c = await db.scalar(
        select(Commitment).where(
            Commitment.id == commitment_id, Commitment.principal_id == session.principal_uuid
        )
    )
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if body.status:
        c.status = body.status
        c.completed_at = datetime.now(timezone.utc) if body.status == "done" else None
    if body.description:
        c.description = body.description
    if "due_date" in body.model_fields_set:
        c.due_date = body.due_date
    c.user_edited = True
    await db.commit()
    return {"id": str(c.id), "status": c.status}


@router.get("/decisions")
async def list_decisions(
    session: CurrentSession, db: DbDep, days: int = Query(default=14, ge=1, le=90)
) -> dict[str, Any]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = await db.execute(
        select(Decision, SourceItem)
        .outerjoin(SourceItem, SourceItem.id == Decision.source_item_id)
        .where(Decision.principal_id == session.principal_uuid, Decision.decided_at >= since)
        .order_by(Decision.decided_at.desc())
    )
    return {
        "decisions": [
            {
                "id": str(d.id),
                "description": d.description,
                "decided_by": d.decided_by,
                "decided_at": d.decided_at.isoformat(),
                "source": {"id": str(s.id), "subject": s.subject, "web_link": s.web_link}
                if s
                else None,
            }
            for d, s in rows
        ]
    }


# --- brief -----------------------------------------------------------------------
def _brief_dict(b: Brief | None) -> dict[str, Any] | None:
    if b is None:
        return None
    return {
        "date": b.brief_date.isoformat(),
        "content": b.content,
        "citations": b.citations,
        "created_at": b.created_at.isoformat(),
    }


@router.get("/briefs/latest")
async def latest_brief(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    b = await db.scalar(
        select(Brief)
        .where(Brief.principal_id == session.principal_uuid, Brief.kind == "daily")
        .order_by(Brief.brief_date.desc())
        .limit(1)
    )
    return {"brief": _brief_dict(b)}


@router.post("/briefs/generate")
async def brief_now(
    session: CurrentSession, db: DbDep, llm: LLMDep, redis: RedisDep
) -> dict[str, Any]:
    principal = await _principal(db, session)
    try:
        brief = await generate_brief(db, llm, principal, redis=redis)
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await write_audit(
        db,
        action="brief.generate",
        actor_type="user",
        actor_id=principal.aad_object_id,
        principal_id=principal.id,
    )
    await db.commit()
    return {"brief": _brief_dict(brief)}


@router.post("/meetings/{item_id}/prep")
async def prep_now(
    item_id: uuid.UUID, session: CurrentSession, db: DbDep, llm: LLMDep
) -> dict[str, Any]:
    principal = await _principal(db, session)
    event = await db.scalar(
        select(SourceItem).where(
            SourceItem.id == item_id,
            SourceItem.principal_id == principal.id,
            SourceItem.source == "calendar",
        )
    )
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    try:
        meeting: Meeting = await generate_prep(db, llm, principal, event)
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await db.commit()
    return {"prep": meeting.prep}


# --- notifications -------------------------------------------------------------------
@router.get("/notifications")
async def notifications(
    session: CurrentSession,
    db: DbDep,
    unread_only: bool = False,
    limit: int = Query(default=30, le=100),
) -> dict[str, Any]:
    stmt = select(Notification).where(Notification.principal_id == session.principal_uuid)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    rows = await db.scalars(stmt.order_by(Notification.created_at.desc()).limit(limit))
    return {
        "notifications": [
            {
                "id": str(n.id),
                "kind": n.kind,
                "title": n.title,
                "body": n.body,
                "link": n.link,
                "read": n.read_at is not None,
                "created_at": n.created_at.isoformat(),
            }
            for n in rows
        ]
    }


@router.post("/notifications/read")
async def mark_read(
    session: CurrentSession, db: DbDep, ids: list[uuid.UUID] | None = None
) -> dict[str, int]:
    stmt = update(Notification).where(
        Notification.principal_id == session.principal_uuid, Notification.read_at.is_(None)
    )
    if ids:
        stmt = stmt.where(Notification.id.in_(ids))
    result = await db.execute(stmt.values(read_at=datetime.now(timezone.utc)))
    await db.commit()
    return {"updated": result.rowcount}  # type: ignore[attr-defined]


class RemindIn(BaseModel):
    # The address, typed by the user, when the server asked to confirm it (409 confirm_address).
    confirm_email: str | None = Field(default=None, max_length=320)


@router.post("/commitments/{commitment_id}/remind", status_code=status.HTTP_201_CREATED)
async def remind(
    commitment_id: uuid.UUID, session: CurrentSession, db: DbDep, body: RemindIn | None = None
) -> dict[str, Any]:
    """Queue a polite reminder email to the person who owes this (approval needed)."""
    from app.intelligence.followthrough import FollowThroughError, propose_reminder

    c = await db.get(Commitment, commitment_id)
    if c is None or c.principal_id != session.principal_uuid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    principal = await db.get(Principal, session.principal_uuid)
    assert principal is not None
    try:
        approval = await propose_reminder(
            db, principal, c, confirmed_email=body.confirm_email if body else None
        )
    except FollowThroughError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return {"approval_id": str(approval.id), "to": approval.payload["to"]}
