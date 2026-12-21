"""Auto-record: which of a person's meetings the desktop app may start recording on its own.

The desktop app polls `GET /api/v1/devices/recordings/schedule` and watches for a call app
using the microphone. When a call starts during one of these meetings it records it ("auto") or
asks first ("ask"). A call with no meeting on the calendar is only ever asked about, never
recorded on its own, because nobody knows who is on it.

Each person picks a mode (preference `auto_record`: off, ask or auto; "auto" by default since
2026-12-17, at the product owner's request: meetings on the calendar are recorded when the call
starts, with the exceptions below, and the recording can be stopped or discarded). The
organisation limits that choice (settings `AUTO_RECORD_*`): Auto can be turned off for everyone,
meetings with external attendees can always be asked about first, and titles with certain words
are never offered at all. The other people on a call can't see a recorder, so meetings with
external attendees, private and tentative meetings, and calls not on the calendar are still asked
about first.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.actions.policy import internal_domains
from app.core import org_settings
from app.db.models import Person, Principal, SourceItem
from app.recordings.service import _skip_event

MODES = ("off", "ask", "auto")
DEFAULT_MODE = "auto"
LOOKAHEAD = timedelta(hours=4)
REFRESH_SECONDS = 300
MAX_MEETINGS = 50
MAX_SCANNED = 200  # rows read before cancelled, all-day, free and declined ones are dropped
DEFAULT_LENGTH = timedelta(hours=1)
UNCONFIRMED = {"notresponded", "tentativelyaccepted"}
MAX_PERSONAL_KEYWORDS = 50


def policy() -> dict[str, Any]:
    return {
        "allow_auto": bool(org_settings.value("auto_record_allow_auto")),
        "external_ask": bool(org_settings.value("auto_record_external_ask")),
        "skip_keywords": list(org_settings.value("auto_record_skip_keywords")),
    }


def mode_for(principal: Principal) -> str:
    """The person's choice, limited by the organisation's policy."""
    mode = (principal.preferences or {}).get("auto_record", DEFAULT_MODE)
    if mode not in MODES:
        mode = DEFAULT_MODE
    if mode == "auto" and not org_settings.value("auto_record_allow_auto"):
        return "ask"
    return mode


def _keywords(principal: Principal) -> list[re.Pattern[str]]:
    """Skip words as whole-word patterns ("HR" matches "HR sync", not "three")."""
    personal = (principal.preferences or {}).get("auto_record_skip") or []
    words = list(org_settings.value("auto_record_skip_keywords")) + [str(w) for w in personal]
    return [
        re.compile(rf"(?<!\w){re.escape(w.strip().lower())}(?!\w)") for w in words if str(w).strip()
    ]


def _response(e: SourceItem) -> str:
    return str((e.extra or {}).get("response") or "").lower()


async def schedule(db: AsyncSession, principal: Principal, now: datetime) -> dict[str, Any]:
    mode = mode_for(principal)
    out: dict[str, Any] = {
        "mode": mode,
        # A call that isn't on the calendar: never recorded without asking.
        "adhoc": "off" if mode == "off" else "ask",
        "meetings": [],
        "refresh_seconds": REFRESH_SECONDS,
    }
    if mode == "off":
        return out
    events = list(
        await db.scalars(
            select(SourceItem)
            .where(
                SourceItem.principal_id == principal.id,
                SourceItem.source == "calendar",
                SourceItem.is_deleted.is_(False),
                SourceItem.occurred_at < now + LOOKAHEAD,
                # No end time: taken to last an hour (as below).
                func.coalesce(SourceItem.ends_at, SourceItem.occurred_at + DEFAULT_LENGTH) > now,
            )
            .order_by(SourceItem.occurred_at)
            .limit(MAX_SCANNED)
        )
    )
    events = [e for e in events if not _skip_event(e) and _response(e) != "declined"]
    events = events[:MAX_MEETINGS]
    person_ids: set[uuid.UUID] = {p for e in events for p in (e.participant_person_ids or [])}
    first_email: dict[uuid.UUID, str] = {}
    if person_ids:
        for p in await db.scalars(select(Person).where(Person.id.in_(person_ids))):
            if p.emails:
                first_email[p.id] = p.emails[0].lower()
    domains = internal_domains(principal)
    keywords = _keywords(principal)
    rules = policy()
    for e in events:
        private = bool((e.extra or {}).get("private"))
        title = (e.subject or "").strip() or "Meeting"
        participants = e.participant_person_ids or []
        emails = [first_email[p] for p in participants if p in first_email]
        # Someone we can't place (no address on file) counts as external: fail safe.
        external = len(emails) < len(participants) or any(
            a.rsplit("@", 1)[-1] not in domains for a in emails
        )
        # Not (yet) accepted: you may not even be going, so never record it on its own.
        unconfirmed = _response(e) in UNCONFIRMED
        lowered = title.lower()
        if any(k.search(lowered) for k in keywords):
            action = "skip"
        elif (
            mode == "auto"
            and not private
            and not unconfirmed
            and not (external and rules["external_ask"])
        ):
            action = "auto"
        else:
            action = "ask"
        out["meetings"].append(
            {
                "id": str(e.id),
                "title": title,
                "start": e.occurred_at.isoformat(),
                "end": (e.ends_at or e.occurred_at + DEFAULT_LENGTH).isoformat(),
                "action": action,
                "external": external,
            }
        )
    return out
