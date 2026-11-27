"""Microsoft Teams connectors: 1:1/group chats and opted-in channels.

Chats: Graph has no per-user chat-message delta without the protected, metered
`getAllMessages` API, so chats sync incrementally by watermark: list the user's chats with
their last-message preview, and for chats with newer activity fetch messages modified since
that chat's watermark (`$filter=lastModifiedDateTime gt …`, ordered desc).

Channels: only channels the CEO opts in to (Settings) are synced, using the channel-messages
delta query; replies are fetched per root message.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar

from sqlalchemy import select

from app.connectors.base import (
    NormalizedItem,
    PersonRef,
    SubscriptionSpec,
    SyncContext,
    SyncStats,
    register,
)
from app.connectors.microsoft.common import graph_ts, parse_graph_datetime, user_path
from app.connectors.microsoft.graph_client import GraphClient, GraphError
from app.core.config import get_settings
from app.db.models import Principal, SyncState
from app.ingestion.text import body_to_text, clean_text

log = logging.getLogger(__name__)

CHAT_SOURCE = "teams_chat"
CHANNEL_SOURCE = "teams_channel"
CHAT_RESOURCE_KEY = "chats"
_PAGE = 50
_MENTION_TAG = re.compile(r"</?at[^>]*>", re.I)


def _member_emails(
    members: list[dict[str, Any]] | None,
) -> dict[str, tuple[str | None, str | None]]:
    """userId (lowercase) -> (email, displayName) from aadUserConversationMember entries."""
    out: dict[str, tuple[str | None, str | None]] = {}
    for m in members or []:
        uid = (m.get("userId") or "").lower()
        if uid:
            email = (m.get("email") or "").lower() or None
            out[uid] = (email, m.get("displayName"))
    return out


def _sender(
    m: dict[str, Any], members: dict[str, tuple[str | None, str | None]]
) -> PersonRef | None:
    user = ((m.get("from") or {}).get("user")) or {}
    uid = (user.get("id") or "").lower()
    if not uid:
        return None
    email, member_name = members.get(uid, (None, None))
    return PersonRef(
        email=email, name=user.get("displayName") or member_name, role="from", aad_id=uid
    )


def message_text(m: dict[str, Any]) -> str:
    body = dict(m.get("body") or {})
    if (body.get("contentType") or "").lower() == "html":
        body["content"] = _MENTION_TAG.sub("", body.get("content") or "")
    text = body_to_text(body, strip_quotes=False)
    attachments = [a.get("name") for a in m.get("attachments") or [] if a.get("name")]
    if attachments:
        text = clean_text(f"{text}\n[Attachments: {', '.join(attachments)}]")
    return text


def normalize_teams_message(
    m: dict[str, Any],
    *,
    source: str,
    container_id: str,
    thread_id: str,
    title: str,
    members: dict[str, tuple[str | None, str | None]],
    member_refs: list[PersonRef],
) -> NormalizedItem | None:
    if m.get("messageType") not in (None, "message"):
        return None  # system events: member added, call started, …
    sender = _sender(m, members)
    created = parse_graph_datetime(m.get("createdDateTime")) or datetime.now(timezone.utc)
    deleted = bool(m.get("deletedDateTime"))
    people = [sender] if sender else []
    people += [r for r in member_refs if not sender or r.aad_id != sender.aad_id]
    return NormalizedItem(
        source=source,
        external_id=f"{container_id}:{m['id']}",
        occurred_at=created,
        thread_id=thread_id,
        subject=m.get("subject") or title,
        body_text="" if deleted else message_text(m),
        web_link=m.get("webUrl"),
        people=people,
        is_deleted=deleted,
        extra={
            "container_id": container_id,
            "message_id": m["id"],
            "reply_to_id": m.get("replyToId"),
            "importance": m.get("importance"),
            "preview": ("" if deleted else message_text(m))[:280],
        },
    )


def _chat_title(
    chat: dict[str, Any], members: dict[str, tuple[str | None, str | None]], me: str
) -> str:
    if chat.get("topic"):
        return str(chat["topic"])
    names = [name or email or "?" for uid, (email, name) in members.items() if uid != me]
    return "Chat with " + ", ".join(names[:5]) if names else "Chat"


class TeamsChatConnector:
    source: ClassVar[str] = CHAT_SOURCE

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]:
        if not get_settings().teams_chat_enabled:
            return []
        # Needs Chat.Read.All (application, protected API) or a delegated token for the user.
        return [
            SubscriptionSpec(
                resource=f"users/{principal.aad_object_id}/chats/getAllMessages",
                change_types="created,updated",
            )
        ]

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        if not get_settings().teams_chat_enabled:
            return []
        state = await ctx.db.scalar(
            select(SyncState).where(
                SyncState.principal_id == ctx.principal.id,
                SyncState.source == CHAT_SOURCE,
                SyncState.resource_key == CHAT_RESOURCE_KEY,
            )
        )
        if state is None:
            state = SyncState(
                principal_id=ctx.principal.id,
                source=CHAT_SOURCE,
                resource_key=CHAT_RESOURCE_KEY,
                backfill_checkpoint={"watermarks": {}},
            )
            ctx.db.add(state)
        await ctx.db.commit()
        return [state]

    async def _chats(self, graph: GraphClient, principal: Principal) -> list[dict[str, Any]]:
        settings = get_settings()
        chats: list[dict[str, Any]] = []
        async for chat in graph.iter_pages(
            f"{user_path(principal)}/chats",
            params={"$expand": "members,lastMessagePreview", "$top": _PAGE},
        ):
            chats.append(chat)
            if len(chats) >= settings.teams_max_chats:
                break
        return chats

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        settings = get_settings()
        now = datetime.now(timezone.utc)
        default_wm = now - timedelta(days=settings.teams_chat_lookback_days)
        checkpoint = dict(state.backfill_checkpoint or {})
        watermarks: dict[str, str] = dict(checkpoint.get("watermarks") or {})
        me = (ctx.principal.aad_object_id or "").lower()
        stats = SyncStats()

        for chat in await self._chats(ctx.graph, ctx.principal):
            chat_id = chat["id"]
            wm = parse_graph_datetime(watermarks.get(chat_id)) or default_wm
            preview_at = parse_graph_datetime(
                (chat.get("lastMessagePreview") or {}).get("createdDateTime")
            ) or parse_graph_datetime(chat.get("lastUpdatedDateTime"))
            if preview_at is not None and preview_at <= wm:
                continue
            members = _member_emails(chat.get("members"))
            title = _chat_title(chat, members, me)
            member_refs = [
                PersonRef(email=email, name=name, role="member", aad_id=uid)
                for uid, (email, name) in members.items()
            ]
            items: list[NormalizedItem] = []
            newest = wm
            try:
                async for m in ctx.graph.iter_pages(
                    f"/chats/{chat_id}/messages",
                    params={
                        "$top": _PAGE,
                        "$orderby": "lastModifiedDateTime desc",
                        "$filter": f"lastModifiedDateTime gt {graph_ts(wm)}",
                    },
                ):
                    modified = parse_graph_datetime(m.get("lastModifiedDateTime"))
                    if modified and modified > newest:
                        newest = modified
                    item = normalize_teams_message(
                        m,
                        source=CHAT_SOURCE,
                        container_id=chat_id,
                        thread_id=chat_id,
                        title=title,
                        members=members,
                        member_refs=member_refs,
                    )
                    if item:
                        items.append(item)
            except GraphError as exc:
                if exc.status in (403, 404):  # left the chat / no access: skip, keep going
                    log.info("skipping chat", extra={"status": exc.status})
                    continue
                raise
            page_stats = await ctx.pipeline.upsert([i for i in items if not i.is_deleted])
            page_stats.deleted = await ctx.pipeline.mark_deleted(
                CHAT_SOURCE, [i.external_id for i in items if i.is_deleted]
            )
            page_stats.pages = 1
            stats.add(page_stats)
            watermarks[chat_id] = newest.isoformat()
            checkpoint["watermarks"] = watermarks
            state.backfill_checkpoint = checkpoint
            state.last_synced_at = now
            state.last_error = None
            await ctx.pipeline.commit()

        # Mark the cursor as having completed a full pass (used by the status page).
        state.delta_link = state.delta_link or "watermark"
        state.last_synced_at = now
        await ctx.db.commit()
        return stats


class TeamsChannelConnector:
    """Opted-in channels; each SyncState.resource_key is "<team_id>/<channel_id>"."""

    source: ClassVar[str] = CHANNEL_SOURCE

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]:
        return []  # per-channel subscriptions are created when a channel is opted in

    @staticmethod
    def channel_subscription(team_id: str, channel_id: str) -> SubscriptionSpec:
        return SubscriptionSpec(
            resource=f"teams/{team_id}/channels/{channel_id}/messages",
            change_types="created,updated,deleted",
        )

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        if not get_settings().teams_channels_enabled:
            return []
        return list(
            await ctx.db.scalars(
                select(SyncState).where(
                    SyncState.principal_id == ctx.principal.id,
                    SyncState.source == CHANNEL_SOURCE,
                )
            )
        )

    async def _team_members(
        self, graph: GraphClient, team_id: str
    ) -> dict[str, tuple[str | None, str | None]]:
        members: list[dict[str, Any]] = []
        try:
            async for m in graph.iter_pages(f"/teams/{team_id}/members"):
                members.append(m)
        except GraphError as exc:
            log.info("team members unavailable", extra={"status": exc.status})
        return _member_emails(members)

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        team_id, channel_id = state.resource_key.split("/", 1)
        checkpoint = dict(state.backfill_checkpoint or {})
        channel_name = checkpoint.get("channel_name") or "channel"
        team_name = checkpoint.get("team_name") or "team"
        title = f"{team_name} › {channel_name}"
        members = await self._team_members(ctx.graph, team_id)
        settings = get_settings()

        params: dict[str, Any] | None = None
        start = checkpoint.get("next_link") or state.delta_link
        if not start:
            since = datetime.now(timezone.utc) - timedelta(days=settings.teams_chat_lookback_days)
            start = f"/teams/{team_id}/channels/{channel_id}/messages/delta"
            params = {"$top": _PAGE, "$filter": f"lastModifiedDateTime gt {graph_ts(since)}"}

        stats = SyncStats()
        try:
            async for page in ctx.graph.delta_pages(start, params=params):
                items: list[NormalizedItem] = []
                for root in page.items:
                    if "@removed" in root:
                        continue
                    thread = f"{channel_id}:{root['id']}"
                    messages = [root]
                    try:
                        async for reply in ctx.graph.iter_pages(
                            f"/teams/{team_id}/channels/{channel_id}/messages/{root['id']}/replies",
                            params={"$top": _PAGE},
                        ):
                            messages.append(reply)
                    except GraphError as exc:
                        if exc.status not in (403, 404):
                            raise
                    for m in messages:
                        item = normalize_teams_message(
                            m,
                            source=CHANNEL_SOURCE,
                            container_id=channel_id,
                            thread_id=thread,
                            title=title,
                            members=members,
                            member_refs=[],
                        )
                        if item:
                            items.append(item)
                page_stats = await ctx.pipeline.upsert([i for i in items if not i.is_deleted])
                removed = [f"{channel_id}:{m['id']}" for m in page.items if "@removed" in m]
                page_stats.deleted = await ctx.pipeline.mark_deleted(
                    CHANNEL_SOURCE, removed + [i.external_id for i in items if i.is_deleted]
                )
                page_stats.pages = 1
                stats.add(page_stats)
                checkpoint["next_link"] = page.next_link
                if page.delta_link:
                    state.delta_link = page.delta_link
                    checkpoint.pop("next_link", None)
                state.backfill_checkpoint = checkpoint
                state.last_synced_at = datetime.now(timezone.utc)
                state.last_error = None
                await ctx.pipeline.commit()
        except GraphError as exc:
            if exc.status == 410:
                state.delta_link = None
                checkpoint.pop("next_link", None)
                state.backfill_checkpoint = checkpoint
                await ctx.db.commit()
            raise
        return stats


register(TeamsChatConnector())
register(TeamsChannelConnector())
