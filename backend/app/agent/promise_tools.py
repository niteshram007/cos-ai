"""Promise tools: the agent commits to later work and the mind loop keeps it (app.mind.intentions).

"Remind me at 3 to call Ravi", "tell me when the Acme contract arrives", or the agent's own "I'll
check back on this at 4": a reminder fires at a time; a watch fires when a newly noticed email,
meeting, document or notification has all the given words in its subject. Either may carry
background work to start when it fires; that work runs under the person's autonomy setting (by
default its plan waits for their approval).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from app.agent.tools.registry import Tool, ToolContext, ToolInputError
from app.intelligence.reports import zone
from app.mind import intentions as I


class MakePromiseIn(BaseModel):
    tell_user: str = Field(
        min_length=3,
        max_length=500,
        description="What to tell the user when it fires, written to them "
        "(e.g. 'Call Ravi about the Q3 budget').",
    )
    when: str | None = Field(
        default=None,
        description="For a reminder: ISO 8601 date-time; without an offset it is the user's "
        "local time (e.g. '2026-12-15T15:00').",
    )
    in_minutes: int | None = Field(
        default=None, ge=1, le=129600, description="For a reminder: minutes from now."
    )
    watch_for: list[str] | None = Field(
        default=None,
        max_length=6,
        description="For a watch: words that must all appear in the subject of a new email, "
        "meeting, document or notification (e.g. ['Acme', 'contract']).",
    )
    then_do: str | None = Field(
        default=None,
        max_length=4000,
        description="Optional: complete instructions for background work to start when it "
        "fires (runs as a task; by default its plan waits for the user's approval).",
    )


class PromiseIdIn(BaseModel):
    promise_id: str


class ListPromisesIn(BaseModel):
    pass


async def _make(ctx: ToolContext, body: MakePromiseIn) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    tz = zone(ctx.principal)
    try:
        due = I.parse_when(body.when, body.in_minutes, tz, now)
        kind = "watch" if body.watch_for and due is None else "reminder"
        if kind == "reminder" and due is None:
            raise I.IntentionError("give a time (when or in_minutes) or words to watch_for")
        i = await I.create(
            ctx.db,
            ctx.principal.id,
            kind=kind,
            text=body.tell_user,
            origin="chat",
            due_at=due,
            watch_terms=body.watch_for,
            task_goal=body.then_do,
            conversation_id=ctx.conversation_id,
            now=now,
        )
    except I.IntentionError as exc:
        raise ToolInputError(str(exc)) from exc
    view = I.intention_view(i, tz)
    return {
        "status": "promised",
        **{k: view[k] for k in ("id", "kind", "due_at", "watch_for", "expires_at")},
        "note": "I'll tell the user in this conversation when it fires.",
    }


async def _list(ctx: ToolContext, body: ListPromisesIn) -> dict[str, Any]:
    tz = zone(ctx.principal)
    rows = await I.open_intentions(ctx.db, ctx.principal.id, origin="chat", limit=30)
    return {"promises": [I.intention_view(i, tz) for i in rows]}


async def _cancel(ctx: ToolContext, body: PromiseIdIn) -> dict[str, Any]:
    try:
        pid = uuid.UUID(body.promise_id)
    except ValueError as exc:
        raise ToolInputError("unknown promise id") from exc
    if not await I.cancel(ctx.db, ctx.principal.id, pid):
        raise ToolInputError("unknown or already finished promise")
    return {"status": "cancelled"}


PROMISE_TOOLS: list[Tool] = [
    Tool(
        name="make_promise",
        description=(
            "Commit to something later and it will be kept even if the user never comes back to "
            "this chat: remind the user at a time (when or in_minutes), or watch for something "
            "(watch_for: words in the subject of a new email, meeting, document or notification) "
            "and tell them when it appears. Optionally start background work then (then_do). "
            "Use it whenever the user asks for a reminder or a heads-up, and whenever you say "
            "you'll follow up on something."
        ),
        input_model=MakePromiseIn,
        handler=_make,
        risk_level="draft",
        side_effect_scope="internal",
    ),
    Tool(
        name="list_promises",
        description="List the reminders and watches you're keeping for the user.",
        input_model=ListPromisesIn,
        handler=_list,
    ),
    Tool(
        name="cancel_promise",
        description="Cancel a reminder or watch when the user no longer wants it.",
        input_model=PromiseIdIn,
        handler=_cancel,
        risk_level="draft",
        side_effect_scope="internal",
    ),
]
