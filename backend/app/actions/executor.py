"""Executes approved (or auto-allowed) actions against Microsoft Graph as the CEO (delegated).

Every action is re-validated immediately before execution because the world may have changed
since it was proposed (thread deleted, meeting cancelled or already started, ...).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.microsoft.common import user_path
from app.connectors.microsoft.graph_client import GraphClient
from app.db.models import Principal, SourceItem


class ActionInvalid(Exception):
    """The action can no longer be executed as proposed."""


def _recipients(addresses: list[str]) -> list[dict[str, Any]]:
    return [{"emailAddress": {"address": a}} for a in addresses]


async def _item(
    db: AsyncSession, principal: Principal, item_id: str | None, source: str
) -> SourceItem:
    if not item_id:
        raise ActionInvalid("missing item id")
    item = await db.scalar(
        select(SourceItem).where(
            SourceItem.id == uuid.UUID(item_id),
            SourceItem.principal_id == principal.id,
            SourceItem.source == source,
        )
    )
    if item is None or item.is_deleted:
        raise ActionInvalid(f"the {source} item no longer exists")
    return item


def _parse_local(value: str, tz_name: str) -> datetime:
    """Meeting times are proposed in the CEO's local time (naive ISO strings)."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo:
        return dt
    try:
        return dt.replace(tzinfo=ZoneInfo(tz_name))
    except (ZoneInfoNotFoundError, ValueError):
        return dt.replace(tzinfo=timezone.utc)


async def revalidate(db: AsyncSession, principal: Principal, tool: str, p: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc)
    if tool in ("send_email", "draft_email") and p.get("reply_to_id"):
        await _item(db, principal, p["reply_to_id"], "mail")
    if tool == "respond_to_invite":
        event = await _item(db, principal, p.get("event_id"), "calendar")
        if event.extra.get("is_cancelled"):
            raise ActionInvalid("the meeting was cancelled")
        if event.occurred_at <= now:
            raise ActionInvalid("the meeting has already started")
    if tool == "schedule_meeting" and _parse_local(p["start"], principal.timezone) <= now:
        raise ActionInvalid("the proposed start time is in the past")
    if tool == "post_teams_message":
        exists = await db.scalar(
            select(SourceItem.id)
            .where(
                SourceItem.principal_id == principal.id,
                SourceItem.source == "teams_chat",
                SourceItem.thread_id == p.get("chat_id"),
            )
            .limit(1)
        )
        if exists is None:
            raise ActionInvalid("unknown Teams chat")


async def execute(
    db: AsyncSession, graph: GraphClient, principal: Principal, tool: str, p: dict[str, Any]
) -> dict[str, Any]:
    await revalidate(db, principal, tool, p)
    base = user_path(principal)

    if tool == "draft_email":
        if p.get("reply_to_id"):
            item = await _item(db, principal, p["reply_to_id"], "mail")
            draft = (
                await graph.request("POST", f"{base}/messages/{item.external_id}/createReply")
            ).json()
            body = {
                "body": {"contentType": "Text", "content": p["body"]},
                "toRecipients": _recipients(p.get("to", [])),
                "ccRecipients": _recipients(p.get("cc", [])),
            }
            draft = (
                await graph.request("PATCH", f"{base}/messages/{draft['id']}", json=body)
            ).json()
        else:
            draft = (
                await graph.request(
                    "POST",
                    f"{base}/messages",
                    json={
                        "subject": p.get("subject", ""),
                        "body": {"contentType": "Text", "content": p["body"]},
                        "toRecipients": _recipients(p.get("to", [])),
                        "ccRecipients": _recipients(p.get("cc", [])),
                    },
                )
            ).json()
        return {"draft_id": draft.get("id"), "web_link": draft.get("webLink")}

    if tool == "send_email":
        if p.get("reply_to_id"):
            item = await _item(db, principal, p["reply_to_id"], "mail")
            await graph.request(
                "POST",
                f"{base}/messages/{item.external_id}/reply",
                json={
                    "message": {
                        "toRecipients": _recipients(p.get("to", [])),
                        "ccRecipients": _recipients(p.get("cc", [])),
                    },
                    "comment": p["body"],
                },
            )
        else:
            await graph.request(
                "POST",
                f"{base}/sendMail",
                json={
                    "message": {
                        "subject": p.get("subject", ""),
                        "body": {"contentType": "Text", "content": p["body"]},
                        "toRecipients": _recipients(p.get("to", [])),
                        "ccRecipients": _recipients(p.get("cc", [])),
                    },
                    "saveToSentItems": True,
                },
            )
        return {"sent": True}

    if tool == "respond_to_invite":
        event = await _item(db, principal, p["event_id"], "calendar")
        action = {"accept": "accept", "tentative": "tentativelyAccept", "decline": "decline"}[
            p["response"]
        ]
        await graph.request(
            "POST",
            f"{base}/events/{event.external_id}/{action}",
            json={"comment": p.get("comment") or "", "sendResponse": True},
        )
        return {"responded": p["response"]}

    if tool == "schedule_meeting":
        created = (
            await graph.request(
                "POST",
                f"{base}/events",
                json={
                    "subject": p["subject"],
                    "body": {"contentType": "Text", "content": p.get("body") or ""},
                    "start": {"dateTime": p["start"], "timeZone": principal.timezone},
                    "end": {"dateTime": p["end"], "timeZone": principal.timezone},
                    "attendees": [
                        {"emailAddress": {"address": a}, "type": "required"} for a in p["attendees"]
                    ],
                    "isOnlineMeeting": bool(p.get("online", True)),
                    **(
                        {"onlineMeetingProvider": "teamsForBusiness"}
                        if p.get("online", True)
                        else {}
                    ),
                },
            )
        ).json()
        return {"event_id": created.get("id"), "web_link": created.get("webLink")}

    if tool == "post_teams_message":
        msg = (
            await graph.request(
                "POST",
                f"/chats/{p['chat_id']}/messages",
                json={"body": {"contentType": "text", "content": p["text"]}},
            )
        ).json()
        return {"message_id": msg.get("id")}

    raise ActionInvalid(f"unknown action {tool!r}")
