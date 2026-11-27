"""Outlook mail connector: per-folder delta sync (the backfill is the first delta round)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar

from sqlalchemy import select

from app.connectors.base import (
    NormalizedItem,
    SubscriptionSpec,
    SyncContext,
    SyncStats,
    register,
)
from app.connectors.microsoft.common import (
    graph_ts,
    parse_graph_datetime,
    people_from,
    person_ref,
    user_path,
)
from app.connectors.microsoft.graph_client import GraphError
from app.core.config import get_settings
from app.db.models import Principal, SyncState
from app.ingestion.text import body_to_text

log = logging.getLogger(__name__)

SOURCE = "mail"
MESSAGE_SELECT = ",".join(
    [
        "id",
        "conversationId",
        "subject",
        "body",
        "bodyPreview",
        "from",
        "toRecipients",
        "ccRecipients",
        "receivedDateTime",
        "sentDateTime",
        "webLink",
        "importance",
        "isRead",
        "isDraft",
        "hasAttachments",
        "flag",
        "categories",
        "parentFolderId",
        "inferenceClassification",
        "internetMessageId",
    ]
)
PREFER = 'odata.maxpagesize=50, outlook.body-content-type="text"'


def normalize_message(m: dict[str, Any], folder: str) -> NormalizedItem:
    people = [p for p in [person_ref(m.get("from"), "from")] if p]
    people += people_from(m.get("toRecipients"), "to")
    people += people_from(m.get("ccRecipients"), "cc")
    occurred = parse_graph_datetime(m.get("receivedDateTime") or m.get("sentDateTime"))
    body = body_to_text(m.get("body"), strip_quotes=True) or (m.get("bodyPreview") or "")
    return NormalizedItem(
        source=SOURCE,
        external_id=m["id"],
        occurred_at=occurred or datetime.now(timezone.utc),
        thread_id=m.get("conversationId"),
        subject=m.get("subject"),
        body_text=body,
        web_link=m.get("webLink"),
        people=people,
        extra={
            "folder": folder,
            "importance": m.get("importance"),
            "is_read": m.get("isRead"),
            "has_attachments": m.get("hasAttachments"),
            "flag": (m.get("flag") or {}).get("flagStatus"),
            "categories": m.get("categories") or [],
            "inference": m.get("inferenceClassification"),
            "internet_message_id": m.get("internetMessageId"),
            "preview": (m.get("bodyPreview") or "")[:280],
        },
    )


class MailConnector:
    source: ClassVar[str] = SOURCE

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]:
        return [
            SubscriptionSpec(
                resource=f"users/{principal.aad_object_id}/messages",
                change_types="created,updated,deleted",
            )
        ]

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        states: list[SyncState] = []
        for folder in get_settings().mail_sync_folders:
            state = await ctx.db.scalar(
                select(SyncState).where(
                    SyncState.principal_id == ctx.principal.id,
                    SyncState.source == SOURCE,
                    SyncState.resource_key == folder,
                )
            )
            if state is None:
                info = await ctx.graph.get_json(
                    f"{user_path(ctx.principal)}/mailFolders/{folder}",
                    params={"$select": "id,displayName"},
                )
                state = SyncState(
                    principal_id=ctx.principal.id,
                    source=SOURCE,
                    resource_key=folder,
                    backfill_checkpoint={"folder_id": info["id"]},
                )
                ctx.db.add(state)
                await ctx.db.flush()
            states.append(state)
        await ctx.db.commit()
        return states

    def _initial(self, ctx: SyncContext, state: SyncState) -> tuple[str, dict[str, str]]:
        since = datetime.now(timezone.utc) - timedelta(days=get_settings().mail_backfill_days)
        path = f"{user_path(ctx.principal)}/mailFolders/{state.resource_key}/messages/delta"
        return path, {
            "$select": MESSAGE_SELECT,
            "$filter": f"receivedDateTime ge {graph_ts(since)}",
        }

    async def _deleted_folder_id(self, ctx: SyncContext, checkpoint: dict[str, Any]) -> str:
        if "deleted_folder_id" not in checkpoint:
            info = await ctx.graph.get_json(
                f"{user_path(ctx.principal)}/mailFolders/deleteditems", params={"$select": "id"}
            )
            checkpoint["deleted_folder_id"] = info["id"]
        return str(checkpoint["deleted_folder_id"])

    async def _resolve_removed(
        self, ctx: SyncContext, ids: list[str], checkpoint: dict[str, Any]
    ) -> list[str]:
        """A message leaving a synced folder may be deleted or just moved (e.g. archived).
        Only treat it as deleted if it no longer exists or now sits in Deleted Items."""
        gone: list[str] = []
        for message_id in ids:
            try:
                m = await ctx.graph.get_json(
                    f"{user_path(ctx.principal)}/messages/{message_id}",
                    params={"$select": "id,parentFolderId"},
                )
            except GraphError as exc:
                if exc.status == 404:
                    gone.append(message_id)
                    continue
                raise
            if m.get("parentFolderId") == await self._deleted_folder_id(ctx, checkpoint):
                gone.append(message_id)
        return gone

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        try:
            return await self._sync(ctx, state)
        except GraphError as exc:
            if exc.status == 410:  # delta token expired / resync required: start over
                log.warning(
                    "mail delta token expired; restarting", extra={"folder": state.resource_key}
                )
                state.delta_link = None
                state.backfill_checkpoint = {
                    k: v for k, v in (state.backfill_checkpoint or {}).items() if k != "next_link"
                }
                await ctx.db.commit()
                return await self._sync(ctx, state)
            raise

    async def _sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        stats = SyncStats()
        checkpoint = dict(state.backfill_checkpoint or {})
        params: dict[str, str] | None = None
        start = checkpoint.get("next_link") or state.delta_link
        if not start:
            start, params = self._initial(ctx, state)
        folder = state.resource_key
        async for page in ctx.graph.delta_pages(start, params=params, headers={"Prefer": PREFER}):
            live = [m for m in page.items if "@removed" not in m and not m.get("isDraft")]
            removed = [m["id"] for m in page.items if "@removed" in m]
            page_stats = await ctx.pipeline.upsert([normalize_message(m, folder) for m in live])
            page_stats.deleted = await ctx.pipeline.mark_deleted(
                SOURCE, await self._resolve_removed(ctx, removed, checkpoint)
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
        return stats


register(MailConnector())
