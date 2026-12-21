"""Read and keep the person's day from chat: one call returns the brief, commitments, to-do and
planner together (fewer model round-trips, each of which re-sends the whole prompt), and
update_todo keeps the to-do list (commitments the person owes) without an approval: it's their
own list, nothing leaves the app. Every call is audited by the agent loop (agent.tool.<name>)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.agent.home import CARDS, Card, build_cards, parse_uuid
from app.agent.tools.registry import Tool, ToolContext, ToolInputError
from app.db.models import Commitment


class OverviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sections: list[Card] = Field(
        default_factory=lambda: list(CARDS),
        description="Any of brief, commitments, todo, planner. Default: all four.",
    )
    day: date | None = Field(default=None, description="Planner day (YYYY-MM-DD); default today.")


class TodoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["add", "done", "reopen", "dismiss", "set_due"]
    text: str | None = Field(default=None, max_length=500, description="For add: the to-do.")
    todo_id: str | None = Field(
        default=None, description="For done/reopen/dismiss/set_due: the id shown as [todo …]."
    )
    due_date: date | None = Field(default=None, description="YYYY-MM-DD (add or set_due).")
    for_whom: str | None = Field(
        default=None, max_length=200, description="Optional: who it is for (a name)."
    )


async def get_overview(ctx: ToolContext, a: OverviewIn) -> dict[str, Any]:
    cards = await build_cards(ctx.db, ctx.principal, list(dict.fromkeys(a.sections)), day=a.day)
    return {"overview": "\n\n".join(c.text for c in cards)}


async def update_todo(ctx: ToolContext, a: TodoIn) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    if a.action == "add":
        if not a.text or not a.text.strip():
            raise ToolInputError("give the to-do text")
        c = Commitment(
            principal_id=ctx.principal.id,
            direction="i_owe",
            description=a.text.strip(),
            due_date=a.due_date,
            counterparty_name=a.for_whom,
            status="open",
            origin="manual",
            user_edited=True,
        )
        ctx.db.add(c)
        await ctx.db.flush()
        return {"status": "done", "todo_id": str(c.id)}

    cid = parse_uuid(a.todo_id or "")
    item = (
        await ctx.db.scalar(
            select(Commitment).where(
                Commitment.id == cid, Commitment.principal_id == ctx.principal.id
            )
        )
        if cid
        else None
    )
    if item is None:
        raise ToolInputError("unknown todo_id; use an id from get_overview")
    c = item
    if a.action == "done":
        c.status, c.completed_at = "done", now
    elif a.action == "reopen":
        c.status, c.completed_at = "open", None
    elif a.action == "dismiss":
        c.status = "dismissed"
    else:
        c.due_date = a.due_date
    c.user_edited = True
    await ctx.db.flush()
    return {"status": "done", "todo": c.description, "state": c.status}


HOME_TOOLS: list[Tool] = [
    Tool(
        name="get_overview",
        description=(
            "The person's day in one call: daily brief, open commitments (owed by and to them), "
            "to-do (incl. emails waiting for their reply, with item ids to reply to) and the "
            "planner (meetings, clashes, free time). Use this first for 'what's on my plate', "
            "'what should I do next', planning or prioritising, instead of several searches."
        ),
        input_model=OverviewIn,
        handler=get_overview,
    ),
    Tool(
        name="update_todo",
        description=(
            "Keep the person's to-do list: add an item, tick one off (done), reopen, dismiss, or "
            "change its due date. Runs straight away; tell them what changed."
        ),
        input_model=TodoIn,
        handler=update_todo,
        risk_level="draft",
        side_effect_scope="internal",
    ),
]
