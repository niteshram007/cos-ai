"""Dashboard read APIs: today's agenda, recent mail, search, people, source status."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio
from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentSession, DbDep
from app.audit.writer import write_audit
from app.core import org_settings
from app.db.models import GraphSubscription, Principal, SourceItem, SyncState
from app.ingestion.embeddings import get_embedder
from app.memory.queries import (
    SearchFilters,
    app_link,
    events_between,
    find_people,
    hybrid_search,
    people_by_ids,
    recent_mail,
)
from app.recordings import autorecord

router = APIRouter(tags=["memory"])

SOURCES = ("mail", "calendar", "teams_chat", "teams_channel", "transcript", "call")


def _zone(name: str | None, fallback: str) -> ZoneInfo:
    for candidate in (name, fallback, "UTC"):
        if not candidate:
            continue
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return ZoneInfo("UTC")


async def _principal(db: DbDep, session: CurrentSession) -> Principal:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    return principal


def _event_dict(e: SourceItem, attendees: dict[Any, Any]) -> dict[str, Any]:
    x = e.extra
    return {
        "id": str(e.id),
        "subject": e.subject,
        "start": e.occurred_at.isoformat(),
        "end": e.ends_at.isoformat() if e.ends_at else None,
        "is_all_day": x.get("is_all_day"),
        "is_cancelled": x.get("is_cancelled"),
        "location": x.get("location"),
        "join_url": x.get("join_url"),
        "response": x.get("response"),
        "show_as": x.get("show_as"),
        "web_link": e.web_link,
        "attendees": [
            {"name": p.display_name, "email": p.emails[0] if p.emails else None}
            for pid in e.participant_person_ids
            if (p := attendees.get(pid))
        ][:20],
    }


@router.get("/calendar/day")
async def calendar_day(
    session: CurrentSession,
    db: DbDep,
    day: date | None = None,
    tz: str | None = Query(default=None, description="IANA zone; defaults to the principal's"),
) -> dict[str, Any]:
    principal = await _principal(db, session)
    zone = _zone(tz, principal.timezone)
    day = day or datetime.now(zone).date()
    start = datetime.combine(day, time.min, tzinfo=zone)
    events = await events_between(db, principal.id, start, start + timedelta(days=1))
    people = await people_by_ids(
        db, list({pid for e in events for pid in e.participant_person_ids})
    )
    return {
        "date": day.isoformat(),
        "timezone": str(zone),
        "events": [_event_dict(e, people) for e in events],
    }


@router.get("/mail/recent")
async def mail_recent(
    session: CurrentSession,
    db: DbDep,
    limit: int = Query(default=15, ge=1, le=100),
    unread_only: bool = False,
) -> dict[str, Any]:
    principal = await _principal(db, session)
    items = await recent_mail(db, principal.id, limit=limit, unread_only=unread_only)
    people = await people_by_ids(db, [i.author_person_id for i in items if i.author_person_id])
    out = []
    for i in items:
        author = people.get(i.author_person_id) if i.author_person_id else None
        out.append(
            {
                "id": str(i.id),
                "subject": i.subject,
                "from": author.display_name if author else None,
                "from_email": author.emails[0] if author and author.emails else None,
                "received": i.occurred_at.isoformat(),
                "preview": i.extra.get("preview"),
                "is_read": i.extra.get("is_read"),
                "importance": i.extra.get("importance"),
                "inference": i.extra.get("inference"),
                "web_link": i.web_link,
            }
        )
    return {"messages": out}


@router.get("/search")
async def search(
    session: CurrentSession,
    db: DbDep,
    q: str = Query(min_length=1, max_length=500),
    source: list[str] | None = Query(default=None),
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(default=10, ge=1, le=50),
) -> dict[str, Any]:
    principal = await _principal(db, session)
    hits = await hybrid_search(
        db,
        principal.id,
        q,
        embedder=get_embedder(),
        filters=SearchFilters(since=since, until=until, sources=source),
        limit=limit,
    )
    return {
        "results": [
            {
                **h.item.as_dict(),
                "app_link": app_link(h.item.source, h.item.id, h.item.extra, h.snippet),
                "snippet": h.snippet,
                "score": h.score,
            }
            for h in hits
        ]
    }


@router.get("/people")
async def people(
    session: CurrentSession, db: DbDep, q: str = Query(min_length=1, max_length=100)
) -> dict[str, Any]:
    principal = await _principal(db, session)
    rows = await find_people(db, principal.id, q)
    return {
        "people": [
            {
                "id": str(p.id),
                "name": p.display_name,
                "emails": p.emails,
                "organization": o.name if o else None,
                "last_interaction_at": p.last_interaction_at.isoformat()
                if p.last_interaction_at
                else None,
            }
            for p, o in rows
        ]
    }


# --- sources ---------------------------------------------------------------------
@router.get("/sources")
async def sources(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    principal = await _principal(db, session)
    states = list(await db.scalars(select(SyncState).where(SyncState.principal_id == principal.id)))
    subs = list(
        await db.scalars(
            select(GraphSubscription).where(
                GraphSubscription.principal_id == principal.id,
                GraphSubscription.status == "active",
            )
        )
    )
    count_rows = await db.execute(
        select(SourceItem.source, func.count())
        .where(SourceItem.principal_id == principal.id, SourceItem.is_deleted.is_(False))
        .group_by(SourceItem.source)
    )
    counts: dict[str, int] = {source: n for source, n in count_rows}
    out: dict[str, Any] = {}
    for source in SOURCES:
        mine = [s for s in states if s.source == source]
        out[source] = {
            "connected": bool(mine),
            "items": counts.get(source, 0),
            "realtime": any(s.source == source for s in subs),
            "backfill_complete": bool(mine) and all(s.delta_link for s in mine),
            "last_synced_at": max(
                (s.last_synced_at for s in mine if s.last_synced_at), default=None
            ),
            "errors": [s.last_error for s in mine if s.last_error],
            "cursors": [s.resource_key for s in mine],
        }
    return {"sources": out, "timezone": principal.timezone}


async def _send_task(name: str, kwargs: dict[str, Any]) -> None:
    from app.workers.celery_app import celery_app

    await anyio.to_thread.run_sync(lambda: celery_app.send_task(name, kwargs=kwargs))


@router.post("/sources/microsoft/connect", status_code=status.HTTP_202_ACCEPTED)
async def connect_microsoft(session: CurrentSession, db: DbDep) -> dict[str, str]:
    """Create subscriptions and start the initial backfill for mail and calendar (async)."""
    principal = await _principal(db, session)
    await _send_task("sources.connect", {"principal_id": str(principal.id)})
    await write_audit(
        db,
        action="sources.connect_requested",
        actor_type="user",
        actor_id=principal.aad_object_id,
        principal_id=principal.id,
    )
    await db.commit()
    return {"status": "started"}


@router.post("/sources/{source}/sync", status_code=status.HTTP_202_ACCEPTED)
async def sync_now(source: str, session: CurrentSession, db: DbDep) -> dict[str, str]:
    if source not in SOURCES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown source")
    principal = await _principal(db, session)
    await _send_task("sync.run", {"principal_id": str(principal.id), "source": source})
    return {"status": "queued"}


class Preferences(BaseModel):
    timezone: str | None = Field(default=None, max_length=64)
    brief_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    vip_emails: list[str] | None = Field(default=None, max_length=200)
    brief_email: bool | None = None
    # Meeting analytics and the private speaking coach (off until the person turns them on).
    meeting_analytics: bool | None = None
    # Average cost of one attendee-hour, for "meeting cost" (0 = don't show).
    meeting_hourly_cost: int | None = Field(default=None, ge=0, le=1_000_000)
    # When a meeting starts, the desktop app: does nothing, asks to record, or records.
    auto_record: Literal["off", "ask", "auto"] | None = None
    # Meetings whose title contains one of these are never offered for recording.
    auto_record_skip: list[Annotated[str, Field(max_length=60)]] | None = Field(
        default=None, max_length=50
    )


@router.get("/me/preferences")
async def get_preferences(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    principal = await _principal(db, session)
    prefs = principal.preferences or {}
    return {
        "timezone": principal.timezone,
        "brief_time": prefs.get("brief_time"),
        "vip_emails": prefs.get("vip_emails", []),
        "brief_email": prefs.get("brief_email", False),
        "meeting_analytics": prefs.get("meeting_analytics", False),
        "meeting_hourly_cost": prefs.get("meeting_hourly_cost", 0),
        # What applies now: an earlier "auto" shows as "ask" once the organisation forbids it.
        "auto_record": autorecord.mode_for(principal),
        "auto_record_skip": prefs.get("auto_record_skip", []),
        "auto_record_policy": autorecord.policy(),
    }


@router.patch("/me/preferences")
async def update_preferences(
    body: Preferences, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    principal = await _principal(db, session)
    if body.timezone is not None:
        try:
            ZoneInfo(body.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "unknown timezone") from exc
        principal.timezone = body.timezone
    prefs = dict(principal.preferences or {})
    if body.brief_time is not None:
        prefs["brief_time"] = body.brief_time
    if body.vip_emails is not None:
        prefs["vip_emails"] = sorted({e.strip().lower() for e in body.vip_emails if "@" in e})
    if body.brief_email is not None:
        prefs["brief_email"] = body.brief_email
    if body.meeting_analytics is not None:
        prefs["meeting_analytics"] = body.meeting_analytics
    if body.meeting_hourly_cost is not None:
        prefs["meeting_hourly_cost"] = body.meeting_hourly_cost
    if body.auto_record is not None:
        if body.auto_record == "auto" and not org_settings.value("auto_record_allow_auto"):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Your organisation doesn't allow recording automatically; choose Ask instead.",
            )
        prefs["auto_record"] = body.auto_record
    if body.auto_record_skip is not None:
        prefs["auto_record_skip"] = sorted({w.strip() for w in body.auto_record_skip if w.strip()})
    principal.preferences = prefs
    await db.commit()
    return {"timezone": principal.timezone, **prefs}
