"""Executes approved (or auto-allowed) actions against Microsoft Graph as the CEO (delegated).

Every action is re-validated immediately before execution because the world may have changed
since it was proposed (thread deleted, meeting cancelled or already started, ...).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote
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
    if tool == "post_teams_message" and not p.get("to"):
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


async def _execute_device_tool(
    db: AsyncSession,
    principal: Principal,
    p: dict[str, Any],
    *,
    redis: Any,
    approval_id: str | None,
    task_id: str | None,
) -> dict[str, Any]:
    from app.db.models import Device
    from app.realtime.bus import DeviceOffline, DeviceTimeout, call_device_tool, is_online
    from app.taskengine.device_tools import preview

    if redis is None:
        raise ActionInvalid("realtime channel unavailable")
    device = await db.get(Device, uuid.UUID(str(p.get("device_id"))))
    if device is None or device.principal_id != principal.id or device.status != "active":
        raise ActionInvalid("the device was revoked or no longer exists")
    if not await is_online(redis, device.id):
        raise ActionInvalid(f"{device.name} is offline")
    tool_input = dict(p.get("input") or {})
    tool_input["_approval_id"] = approval_id
    try:
        result = await call_device_tool(
            redis, device.id, str(p["tool"]), tool_input, task_id=task_id, timeout=120
        )
    except (DeviceOffline, DeviceTimeout) as exc:
        raise ActionInvalid(
            f"{device.name} did not complete the action ({type(exc).__name__})"
        ) from exc
    if not result.get("ok"):
        raise ActionInvalid(f"{device.name} refused or failed: {str(result.get('error'))[:300]}")
    return {
        "device": device.name,
        "tool": p["tool"],
        "output": preview(result.get("output"), 4_000),
    }


async def execute(
    db: AsyncSession,
    graph: GraphClient,
    principal: Principal,
    tool: str,
    p: dict[str, Any],
    *,
    redis: Any = None,
    approval_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    if tool == "device_tool":
        return await _execute_device_tool(
            db, principal, p, redis=redis, approval_id=approval_id, task_id=task_id
        )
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
        chat_id = p.get("chat_id")
        if p.get("to"):
            # A 1:1 chat with a colleague: Graph returns the existing chat when there is one.
            bind = "https://graph.microsoft.com/v1.0/users"
            chat = (
                await graph.request(
                    "POST",
                    "/chats",
                    json={
                        "chatType": "oneOnOne",
                        "members": [
                            {
                                "@odata.type": "#microsoft.graph.aadUserConversationMember",
                                "roles": ["owner"],
                                "user@odata.bind": f"{bind}('{principal.aad_object_id}')",
                            },
                            {
                                "@odata.type": "#microsoft.graph.aadUserConversationMember",
                                "roles": ["owner"],
                                "user@odata.bind": f"{bind}('{quote(p['to'], safe='@.')}')",
                            },
                        ],
                    },
                )
            ).json()
            chat_id = chat.get("id")
            if not chat_id:
                raise ActionInvalid("Teams did not open a chat with that person")
        msg = (
            await graph.request(
                "POST",
                f"/chats/{chat_id}/messages",
                json={"body": {"contentType": "text", "content": p["text"]}},
            )
        ).json()
        return {"message_id": msg.get("id"), "chat_id": chat_id}

    raise ActionInvalid(f"unknown action {tool!r}")
