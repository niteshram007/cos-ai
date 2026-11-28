"""Agent tools that act. None of them touches Graph directly: each goes through the policy
engine, which either executes now (drafts, CEO-approved rules), queues an approval, or refuses."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from app.actions.executor import ActionInvalid, execute
from app.actions.policy import PolicyInput, evaluate
from app.actions.service import propose
from app.agent.tools.registry import Tool, ToolContext
from app.audit.writer import write_audit
from app.auth.token_store import ReauthRequired
from app.connectors.microsoft.common import user_path
from app.connectors.microsoft.graph_client import GraphError

Email = str


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmailInput(_Input):
    to: list[Email] = Field(min_length=1, max_length=20)
    cc: list[Email] = Field(default_factory=list, max_length=20)
    subject: str = Field(default="", max_length=300, description="Ignored for replies.")
    body: str = Field(min_length=1, max_length=20_000, description="Plain text.")
    reply_to_id: str | None = Field(
        default=None, description="Item id of the email being replied to."
    )
    rationale: str = Field(max_length=500, description="Why the CEO would want this.")


class RespondInviteInput(_Input):
    event_id: str
    response: Literal["accept", "tentative", "decline"]
    comment: str | None = Field(default=None, max_length=2_000)
    rationale: str = Field(max_length=500)


class ScheduleMeetingInput(_Input):
    subject: str = Field(min_length=1, max_length=300)
    attendees: list[Email] = Field(min_length=1, max_length=30)
    start: str = Field(description="Local time in the CEO's timezone, YYYY-MM-DDTHH:MM.")
    end: str = Field(description="Local time in the CEO's timezone, YYYY-MM-DDTHH:MM.")
    body: str | None = Field(default=None, max_length=5_000)
    online: bool = True
    rationale: str = Field(max_length=500)


class PostTeamsInput(_Input):
    chat_id: str = Field(description="thread_id of a Teams chat item.")
    text: str = Field(min_length=1, max_length=4_000)
    rationale: str = Field(max_length=500)


class FindTimesInput(_Input):
    attendees: list[Email] = Field(min_length=1, max_length=20)
    duration_minutes: int = Field(ge=15, le=240)
    window_start: date
    window_end: date


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


async def _act(
    ctx: ToolContext,
    *,
    tool: str,
    risk: Literal["draft", "act"],
    payload: dict[str, Any],
    recipients: list[str],
    summary: str,
    rationale: str | None,
    reply_to: uuid.UUID | None = None,
    related: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    decision = await evaluate(
        ctx.db,
        ctx.principal,
        PolicyInput(
            tool=tool,
            risk_level=risk,
            recipients=recipients,
            reply_to_item_id=reply_to,
            related_item_ids=related or [],
            ceo_texts=ctx.ceo_texts,
        ),
    )
    await write_audit(
        ctx.db,
        action=f"policy.{decision.verdict}.{tool}",
        actor_type="agent",
        actor_id="chat",
        principal_id=ctx.principal.id,
        details={"payload": payload, "reason": decision.reason, "warnings": decision.warnings},
    )
    if decision.verdict == "deny":
        return {"status": "refused", "reason": decision.reason}
    if decision.verdict == "auto":
        if ctx.graph is None:
            return {"status": "unavailable", "reason": "Microsoft 365 actions are not connected."}
        try:
            result = await execute(ctx.db, ctx.graph, ctx.principal, tool, payload)
        except (ActionInvalid, GraphError) as exc:
            return {"status": "failed", "reason": str(exc)}
        except ReauthRequired:
            return {"status": "unavailable", "reason": "The CEO needs to sign in again."}
        await write_audit(
            ctx.db,
            action=f"action.executed.{tool}",
            actor_type="agent",
            actor_id="chat",
            principal_id=ctx.principal.id,
            details={"payload": payload, "result": result, "basis": decision.reason},
        )
        return {
            "status": "done",
            "basis": decision.reason,
            "result": result,
            "warnings": decision.warnings,
        }
    approval = await propose(
        ctx.db,
        ctx.principal,
        tool=tool,
        payload=payload,
        summary=summary,
        rationale=rationale,
        warnings=decision.warnings,
        source_item_ids=[i for i in [reply_to, *(related or [])] if i],
        conversation_id=ctx.conversation_id,
        task_id=ctx.task_id,
    )
    ctx.events.append(
        (
            "approval",
            {
                "id": str(approval.id),
                "tool": tool,
                "summary": approval.summary,
                "warnings": decision.warnings,
                "payload": payload,
            },
        )
    )
    return {
        "status": "pending_approval",
        "approval_id": str(approval.id),
        "note": "Queued for the CEO's approval in Approvals. It has NOT been sent or done yet.",
        "warnings": decision.warnings,
    }


async def draft_email(ctx: ToolContext, a: EmailInput) -> dict[str, Any]:
    payload = a.model_dump(exclude={"rationale"})
    return await _act(
        ctx,
        tool="draft_email",
        risk="draft",
        payload=payload,
        recipients=[*a.to, *a.cc],
        summary=f"Draft to {', '.join(a.to)}: {a.subject or '(reply)'}",
        rationale=a.rationale,
        reply_to=_uuid(a.reply_to_id),
    )


async def send_email(ctx: ToolContext, a: EmailInput) -> dict[str, Any]:
    payload = a.model_dump(exclude={"rationale"})
    return await _act(
        ctx,
        tool="send_email",
        risk="act",
        payload=payload,
        recipients=[*a.to, *a.cc],
        summary=f"{'Reply' if a.reply_to_id else 'Email'} to {', '.join(a.to)}"
        + (f": {a.subject}" if a.subject else ""),
        rationale=a.rationale,
        reply_to=_uuid(a.reply_to_id),
    )


async def respond_to_invite(ctx: ToolContext, a: RespondInviteInput) -> dict[str, Any]:
    event_id = _uuid(a.event_id)
    if event_id is None:
        return {"status": "refused", "reason": "invalid event id"}
    return await _act(
        ctx,
        tool="respond_to_invite",
        risk="act",
        payload=a.model_dump(exclude={"rationale"}),
        recipients=[],
        summary=f"{a.response.capitalize()} meeting invitation",
        rationale=a.rationale,
        related=[event_id],
    )


async def schedule_meeting(ctx: ToolContext, a: ScheduleMeetingInput) -> dict[str, Any]:
    try:
        start, end = datetime.fromisoformat(a.start), datetime.fromisoformat(a.end)
    except ValueError:
        return {"status": "refused", "reason": "start/end must be YYYY-MM-DDTHH:MM"}
    if end <= start:
        return {"status": "refused", "reason": "end must be after start"}
    return await _act(
        ctx,
        tool="schedule_meeting",
        risk="act",
        payload=a.model_dump(exclude={"rationale"}),
        recipients=a.attendees,
        summary=f"Schedule '{a.subject}' {a.start.replace('T', ' ')} with {', '.join(a.attendees)}",
        rationale=a.rationale,
    )


async def post_teams_message(ctx: ToolContext, a: PostTeamsInput) -> dict[str, Any]:
    from sqlalchemy import select

    from app.db.models import SourceItem

    anchor = await ctx.db.scalar(
        select(SourceItem.id)
        .where(
            SourceItem.principal_id == ctx.principal.id,
            SourceItem.source == "teams_chat",
            SourceItem.thread_id == a.chat_id,
        )
        .limit(1)
    )
    if anchor is None:
        return {
            "status": "refused",
            "reason": "Unknown Teams chat; only chats the CEO is in can be used.",
        }
    return await _act(
        ctx,
        tool="post_teams_message",
        risk="act",
        payload=a.model_dump(exclude={"rationale"}),
        recipients=[],
        summary=f"Teams message: {a.text[:80]}",
        rationale=a.rationale,
        related=[anchor],
    )


async def find_meeting_times(ctx: ToolContext, a: FindTimesInput) -> dict[str, Any]:
    if ctx.graph is None:
        return {"error": "Microsoft 365 is not connected for actions."}
    if a.window_end < a.window_start or (a.window_end - a.window_start).days > 14:
        return {"error": "window must be at most 14 days"}
    tz = ctx.principal.timezone
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        tz = "UTC"
    body = {
        "attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in a.attendees],
        "timeConstraint": {
            "activityDomain": "work",
            "timeSlots": [
                {
                    "start": {
                        "dateTime": datetime.combine(a.window_start, time(0)).isoformat(),
                        "timeZone": tz,
                    },
                    "end": {
                        "dateTime": datetime.combine(
                            a.window_end + timedelta(days=1), time(0)
                        ).isoformat(),
                        "timeZone": tz,
                    },
                }
            ],
        },
        "meetingDuration": f"PT{a.duration_minutes}M",
        "maxCandidates": 5,
        "isOrganizerOptional": False,
        "returnSuggestionReasons": True,
    }
    try:
        data = (
            await ctx.graph.request(
                "POST",
                f"{user_path(ctx.principal)}/findMeetingTimes",
                json=body,
                headers={"Prefer": f'outlook.timezone="{tz}"'},
            )
        ).json()
    except GraphError as exc:
        return {"error": f"Graph {exc.status} {exc.code}"}
    return {
        "timezone": tz,
        "empty_reason": data.get("emptySuggestionsReason") or None,
        "suggestions": [
            {
                "start": s["meetingTimeSlot"]["start"]["dateTime"][:16],
                "end": s["meetingTimeSlot"]["end"]["dateTime"][:16],
                "confidence": s.get("confidence"),
                "reason": s.get("suggestionReason"),
            }
            for s in data.get("meetingTimeSuggestions", [])
        ],
    }


ACTION_TOOLS: list[Tool] = [
    Tool(
        name="draft_email",
        description=(
            "Create a draft email (new or reply) in the CEO's Outlook Drafts. Nothing is sent. "
            "Use for anything the CEO may want to edit."
        ),
        input_model=EmailInput,
        handler=draft_email,
        risk_level="draft",
        side_effect_scope="internal",
    ),
    Tool(
        name="send_email",
        description=(
            "Propose sending an email or reply as the CEO. Queued for the CEO's approval unless "
            "their rules allow it. Recipients must be addresses the CEO gave you or known contacts."
        ),
        input_model=EmailInput,
        handler=send_email,
        risk_level="act",
        reversible=False,
        side_effect_scope="external",
    ),
    Tool(
        name="respond_to_invite",
        description="Propose accepting, tentatively accepting or declining a meeting invitation.",
        input_model=RespondInviteInput,
        handler=respond_to_invite,
        risk_level="act",
        reversible=False,
        side_effect_scope="external",
    ),
    Tool(
        name="schedule_meeting",
        description=(
            "Propose a new meeting (Teams by default) with attendees at a given local time."
        ),
        input_model=ScheduleMeetingInput,
        handler=schedule_meeting,
        risk_level="act",
        reversible=True,
        side_effect_scope="external",
    ),
    Tool(
        name="post_teams_message",
        description="Propose posting a message to one of the CEO's Teams chats.",
        input_model=PostTeamsInput,
        handler=post_teams_message,
        risk_level="act",
        reversible=False,
        side_effect_scope="external",
    ),
    Tool(
        name="find_meeting_times",
        description="Find free slots for the CEO and attendees within a date window (max 14 days).",
        input_model=FindTimesInput,
        handler=find_meeting_times,
    ),
]
