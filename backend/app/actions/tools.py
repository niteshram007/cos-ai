"""Agent tools that act. None of them touches Graph directly: each goes through the policy
engine, which either executes now (drafts, CEO-approved rules), queues an approval, or refuses."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.actions.executor import ActionInvalid, execute
from app.actions.policy import PolicyInput, evaluate
from app.actions.service import propose
from app.agent.tools.registry import Tool, ToolContext
from app.audit.writer import write_audit
from app.auth.token_store import ReauthRequired
from app.connectors.microsoft.common import user_path
from app.connectors.microsoft.graph_client import GraphError
from app.db.models import Person, SourceItem

Email = str


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmailInput(_Input):
    to: list[Email] = Field(
        default_factory=list,
        max_length=20,
        description="Required for a new email. For a reply, leave empty to answer everyone on "
        "the chain (or only the sender with reply_all=false).",
    )
    cc: list[Email] = Field(default_factory=list, max_length=20)
    subject: str = Field(default="", max_length=300, description="Ignored for replies.")
    body: str = Field(min_length=1, max_length=20_000, description="Plain text.")
    reply_to_id: str | None = Field(
        default=None,
        description="Item id of an email in the chain being answered: the reply goes into that "
        "same thread (to its latest message). Always set it when answering an email.",
    )
    reply_all: bool = Field(
        default=True, description="Replies: everyone on the chain (default) or just the sender."
    )
    rationale: str = Field(max_length=500, description="Why the CEO would want this.")

    @model_validator(mode="after")
    def _needs_recipients(self) -> EmailInput:
        if not self.to and not self.reply_to_id:
            raise ValueError("a new email needs at least one recipient in 'to'")
        return self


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
    chat_id: str | None = Field(
        default=None, description="thread_id of a Teams chat item (to answer in that chat)."
    )
    to: Email | None = Field(
        default=None,
        description="Or a colleague's work email: a 1:1 Teams message to them (the existing "
        "chat with them, or a new one).",
    )
    text: str = Field(min_length=1, max_length=4_000)
    rationale: str = Field(max_length=500)

    @model_validator(mode="after")
    def _one_target(self) -> PostTeamsInput:
        if bool(self.chat_id) == bool(self.to):
            raise ValueError("give either chat_id or to")
        return self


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
    notes: list[str] | None = None,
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
    if notes:
        decision.warnings = [*decision.warnings, *notes]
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


def _addresses(recipients: Any) -> list[str]:
    out: list[str] = []
    for r in recipients or []:
        addr = ((r or {}).get("emailAddress") or {}).get("address")
        if addr:
            out.append(str(addr).strip().lower())
    return out


async def _latest_in_chain(ctx: ToolContext, item_id: uuid.UUID) -> SourceItem | None:
    """The newest received email in the same thread (the reply then quotes the whole chain);
    the given email itself when it is the newest or has no thread."""
    item = await ctx.db.scalar(
        select(SourceItem).where(
            SourceItem.id == item_id,
            SourceItem.principal_id == ctx.principal.id,
            SourceItem.source == "mail",
            SourceItem.is_deleted.is_(False),
        )
    )
    if item is None or not item.thread_id:
        return item
    latest = await ctx.db.scalar(
        select(SourceItem)
        .where(
            SourceItem.principal_id == ctx.principal.id,
            SourceItem.source == "mail",
            SourceItem.thread_id == item.thread_id,
            SourceItem.is_deleted.is_(False),
            SourceItem.extra["folder"].astext == "inbox",
            SourceItem.occurred_at >= item.occurred_at,
        )
        .order_by(SourceItem.occurred_at.desc())
        .limit(1)
    )
    return latest or item


async def _chain_people(ctx: ToolContext, item: SourceItem) -> tuple[list[str], list[str]]:
    """(to, cc) for a reply-all to `item`, without the CEO: from Outlook when connected (exact
    To/Cc), else from the people stored with the email (sender in To, the others in Cc)."""
    me = {ctx.principal.email.lower()}
    if ctx.graph is not None:
        try:
            m = (
                await ctx.graph.request(
                    "GET",
                    f"{user_path(ctx.principal)}/messages/{item.external_id}",
                    params={"$select": "from,toRecipients,ccRecipients"},
                )
            ).json()
            heads = _addresses([m.get("from")]) + _addresses(m.get("toRecipients"))
            first = [a for a in dict.fromkeys(heads) if a not in me]
            rest = _addresses(m.get("ccRecipients"))
            return first, [a for a in dict.fromkeys(rest) if a not in me and a not in first]
        except (GraphError, ReauthRequired, ValueError):
            pass
    ids = [i for i in [item.author_person_id, *item.participant_person_ids] if i]
    people = {
        p.id: p
        for p in await ctx.db.scalars(
            select(Person).where(Person.principal_id == ctx.principal.id, Person.id.in_(ids))
        )
    }
    to: list[str] = []
    cc: list[str] = []
    for i in ids:
        p = people.get(i)
        addr = (p.emails[0].lower() if p and p.emails else None) if p else None
        if not addr or addr in me or addr in to or addr in cc:
            continue
        (to if i == item.author_person_id else cc).append(addr)
    # Stored participants are in no particular order (ingestion sorts them by id): sort Cc so
    # the same email always gives the same card. Outlook's own order is used when reachable.
    return to, sorted(cc)


async def _email_payload(
    ctx: ToolContext, a: EmailInput
) -> tuple[dict[str, Any], uuid.UUID | None, list[str]] | dict[str, Any]:
    """The payload to propose, the replied-to item and notes for the approval card; or a
    refusal."""
    payload = a.model_dump(exclude={"rationale"})
    if not a.reply_to_id:
        return payload, None, []
    rid = _uuid(a.reply_to_id)
    item = await _latest_in_chain(ctx, rid) if rid else None
    if item is None:
        return {"status": "refused", "reason": "reply_to_id is not an email the CEO has"}
    payload["reply_to_id"] = str(item.id)
    notes: list[str] = []
    to, cc = [r.lower() for r in a.to], [r.lower() for r in a.cc]
    chain_to, chain_cc = await _chain_people(ctx, item)
    if not to:
        to = chain_to[:1] if not a.reply_all else chain_to
        cc = cc if not a.reply_all else list(dict.fromkeys([*cc, *chain_cc]))
        cc = [c for c in cc if c not in to]
    if not to:
        return {"status": "refused", "reason": "no one to reply to on that email; give 'to'"}
    on_chain = set(chain_to) | set(chain_cc)
    newcomers = [r for r in [*to, *cc] if on_chain and r not in on_chain]
    if newcomers:
        notes.append(
            f"Not on this email chain: {', '.join(newcomers)}. They will see the earlier "
            "messages quoted below the reply."
        )
    payload.update({"to": to, "cc": cc, "subject": item.subject or ""})
    return payload, item.id, notes


async def draft_email(ctx: ToolContext, a: EmailInput) -> dict[str, Any]:
    built = await _email_payload(ctx, a)
    if isinstance(built, dict):
        return built
    payload, reply_to, notes = built
    return await _act(
        ctx,
        tool="draft_email",
        risk="draft",
        payload=payload,
        recipients=[*payload["to"], *payload["cc"]],
        summary=f"{'Draft reply (same email chain)' if reply_to else 'Draft'} to "
        + ", ".join(payload["to"])
        + f": {payload['subject'] or '(no subject)'}",
        rationale=a.rationale,
        reply_to=reply_to,
        notes=notes,
    )


async def send_email(ctx: ToolContext, a: EmailInput) -> dict[str, Any]:
    built = await _email_payload(ctx, a)
    if isinstance(built, dict):
        return built
    payload, reply_to, notes = built
    return await _act(
        ctx,
        tool="send_email",
        risk="act",
        payload=payload,
        recipients=[*payload["to"], *payload["cc"]],
        summary=f"{'Reply (same email chain)' if reply_to else 'Email'} to "
        + ", ".join(payload["to"])
        + (f": {payload['subject']}" if payload["subject"] else ""),
        rationale=a.rationale,
        reply_to=reply_to,
        notes=notes,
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
    if a.to:
        from app.actions.policy import internal_domains, is_internal

        to = a.to.strip().lower()
        if not is_internal(to, internal_domains(ctx.principal)):
            return {
                "status": "refused",
                "reason": "Teams messages by address go to colleagues in the organisation only; "
                "for someone outside, send an email.",
            }
        return await _act(
            ctx,
            tool="post_teams_message",
            risk="act",
            payload={"to": to, "text": a.text, "chat_id": None},
            recipients=[to],
            summary=f"Teams message to {to}: {a.text[:80]}",
            rationale=a.rationale,
        )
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
        payload={"chat_id": a.chat_id, "text": a.text, "to": None},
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
            "Propose sending an email or reply as the CEO. Queued for the CEO's approval (they "
            "see and can edit it in chat) unless their rules allow it. To answer an email, set "
            "reply_to_id: the reply goes into the same email chain, by default to everyone on "
            "it; never start a new email for a reply. Recipients must be addresses the CEO gave "
            "you, people on the chain, or known contacts."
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
        description=(
            "Propose a Teams message as the CEO: in one of their chats (chat_id, e.g. to answer "
            "there) or 1:1 to a colleague by work email (to). Queued for approval."
        ),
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
