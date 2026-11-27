from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.connectors.base import PersonRef, PersonRole
from app.db.models import Principal

_FRACTION = re.compile(r"\.(\d{6})\d+")


def user_path(principal: Principal) -> str:
    """`/users/{id}` works for both app-only and delegated tokens (a user reading their own
    mailbox by id), so connectors never need `/me`."""
    return f"/users/{principal.aad_object_id}"


def parse_graph_datetime(value: str | None, tz_name: str | None = None) -> datetime | None:
    """Parse Graph timestamps: '2026-11-27T09:00:00Z' or '2026-11-27T09:00:00.0000000' with a
    separate timeZone (we request UTC via `Prefer: outlook.timezone="UTC"`)."""
    if not value:
        return None
    value = _FRACTION.sub(r".\1", value.replace("Z", "+00:00"))
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        tz: Any = timezone.utc
        if tz_name and tz_name.upper() not in ("UTC", "COORDINATED UNIVERSAL TIME"):
            try:
                tz = ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError):
                tz = timezone.utc
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def graph_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def person_ref(recipient: dict[str, Any] | None, role: PersonRole) -> PersonRef | None:
    addr = (recipient or {}).get("emailAddress") or {}
    email = (addr.get("address") or "").strip()
    if "@" not in email:
        return None
    return PersonRef(email=email.lower(), name=addr.get("name") or None, role=role)


def people_from(entries: list[dict[str, Any]] | None, role: PersonRole) -> list[PersonRef]:
    return [ref for e in entries or [] if (ref := person_ref(e, role))]
