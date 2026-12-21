"""Colleagues' Teams availability from chat (2026-12-21): "is Ravi free?", "who's in a call?".

Reads Microsoft Teams presence with the person's own token (delegated Presence.Read.All). Until
an administrator grants that permission in Microsoft Entra, Graph answers 403 and the tool says
so plainly; it switches on by itself once granted (app.connectors.microsoft.permissions).
Live data: never in chat's answer reuse (it is not in _READ_ONLY)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from app.agent.tools.registry import Tool, ToolContext, ToolInputError
from app.auth.token_store import ReauthRequired
from app.connectors.microsoft.graph_client import GraphError
from app.memory.queries import find_people

_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")

AVAILABILITY = {
    "Available": "available",
    "AvailableIdle": "available (idle)",
    "Away": "away",
    "BeRightBack": "back soon",
    "Busy": "busy",
    "BusyIdle": "busy",
    "DoNotDisturb": "do not disturb",
    "Offline": "offline",
    "PresenceUnknown": "unknown",
}
ACTIVITY = {
    "InACall": "in a call",
    "InAConferenceCall": "in a conference call",
    "InAMeeting": "in a meeting",
    "Presenting": "presenting",
    "OutOfOffice": "out of office",
    "Inactive": "inactive",
    "Focusing": "focusing",
    "UrgentInterruptionsOnly": "urgent interruptions only",
}
NOT_GRANTED = (
    "Teams availability isn't switched on yet. An administrator needs to grant the "
    "Presence.Read.All permission (delegated, with admin consent) to the app in Microsoft Entra."
)


class AvailabilityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    people: list[str] = Field(
        min_length=1, max_length=10, description="Colleagues' names or email addresses."
    )


async def _resolve(ctx: ToolContext, query: str) -> tuple[str | None, str]:
    """(Entra object id, label) for a name or address; id None when not found."""
    assert ctx.graph is not None
    q = query.strip()
    email = q if "@" in q else None
    label = q
    if email is None:
        rows = await find_people(ctx.db, ctx.principal.id, q, limit=1)
        if rows:
            person = rows[0][0]
            label = person.display_name or q
            if person.aad_object_id and _GUID.match(person.aad_object_id):
                return person.aad_object_id, label
            email = person.emails[0] if person.emails else None
    if email is None:
        return None, label
    try:
        u = await ctx.graph.get_json(f"/users/{quote(email)}", params={"$select": "id,displayName"})
    except GraphError:
        return None, label
    return (str(u["id"]) if u.get("id") else None), str(u.get("displayName") or label)


async def check_availability(ctx: ToolContext, a: AvailabilityIn) -> dict[str, Any]:
    if ctx.graph is None:
        raise ToolInputError("Microsoft 365 isn't connected, so Teams availability can't be read.")
    found: dict[str, str] = {}
    unknown: list[str] = []
    try:
        for q in dict.fromkeys(a.people):
            oid, label = await _resolve(ctx, q)
            if oid:
                found[oid] = label
            else:
                unknown.append(q)
        if not found:
            return {"availability": f"Couldn't find {', '.join(unknown)} in the directory."}
        r = await ctx.graph.request(
            "POST", "/communications/getPresencesByUserId", json={"ids": list(found)}
        )
    except GraphError as exc:
        if exc.status in (401, 403):
            return {"availability": NOT_GRANTED}
        raise ToolInputError("Teams availability couldn't be read just now.") from exc
    except ReauthRequired as exc:
        raise ToolInputError(
            "The Microsoft 365 sign-in has expired; reconnect it in Settings."
        ) from exc
    lines = []
    for p in r.json().get("value", []):
        label = found.get(str(p.get("id")), "Someone")
        state = AVAILABILITY.get(str(p.get("availability")), "unknown")
        activity = ACTIVITY.get(str(p.get("activity")))
        lines.append(f"- {label}: {state}{f', {activity}' if activity else ''}")
    if unknown:
        lines.append(f"Not found in the directory: {', '.join(unknown)}")
    return {"availability": "\n".join(lines) or "No availability returned."}


PEOPLE_TOOLS: list[Tool] = [
    Tool(
        name="check_availability",
        description=(
            "Colleagues' Microsoft Teams availability right now (available, busy, in a call or "
            "meeting, away, out of office). Use for 'is X free / around / in a call?' or before "
            "suggesting the person call or message someone. Live; always call it, don't guess."
        ),
        input_model=AvailabilityIn,
        handler=check_availability,
    ),
]
