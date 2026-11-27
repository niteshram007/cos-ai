"""Outlook calendar connector: calendarView delta over a rolling window (past + future), which
expands recurring series into occurrences — what "today's meetings" needs."""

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

SOURCE = "calendar"
RESOURCE_KEY = "calendarView"
PREFER = 'odata.maxpagesize=50, outlook.timezone="UTC", outlook.body-content-type="text"'


def normalize_event(e: dict[str, Any]) -> NormalizedItem:
    start = (e.get("start") or {}).get("dateTime")
    end = (e.get("end") or {}).get("dateTime")
    start_tz = (e.get("start") or {}).get("timeZone")
    end_tz = (e.get("end") or {}).get("timeZone")
    people = [p for p in [person_ref(e.get("organizer"), "organizer")] if p]
    people += people_from(e.get("attendees"), "attendee")
    online = e.get("onlineMeeting") or {}
    sensitivity = (e.get("sensitivity") or "normal").lower()
    if sensitivity in get_settings().llm_excluded_sensitivity:
        # Like Outlook's delegate view: keep the time slot, drop subject and content.
        return NormalizedItem(
            source=SOURCE,
            external_id=e["id"],
            occurred_at=parse_graph_datetime(start, start_tz) or datetime.now(timezone.utc),
            ends_at=parse_graph_datetime(end, end_tz),
            subject="Private appointment",
            body_text="",
            web_link=e.get("webLink"),
            people=[],
            sensitivity=sensitivity,
            extra={
                "private": True,
                "is_all_day": e.get("isAllDay"),
                "is_cancelled": e.get("isCancelled"),
                "show_as": e.get("showAs"),
            },
        )
    return NormalizedItem(
        source=SOURCE,
        external_id=e["id"],
        occurred_at=parse_graph_datetime(start, start_tz) or datetime.now(timezone.utc),
        ends_at=parse_graph_datetime(end, end_tz),
        thread_id=e.get("seriesMasterId") or e.get("iCalUId"),
        subject=e.get("subject"),
        # Invitation bodies are mostly join links/boilerplate; keep them, they hold agendas too.
        body_text=body_to_text(e.get("body"), strip_quotes=False) or (e.get("bodyPreview") or ""),
        web_link=e.get("webLink"),
        people=people,
        sensitivity=e.get("sensitivity"),
        extra={
            "is_all_day": e.get("isAllDay"),
            "is_cancelled": e.get("isCancelled"),
            "location": (e.get("location") or {}).get("displayName") or None,
            "is_online": e.get("isOnlineMeeting"),
            "join_url": online.get("joinUrl"),
            "show_as": e.get("showAs"),
            "response": (e.get("responseStatus") or {}).get("response"),
            "type": e.get("type"),
            "importance": e.get("importance"),
            "categories": e.get("categories") or [],
            "attendee_responses": {
                (a.get("emailAddress") or {}).get("address", "").lower(): (
                    a.get("status") or {}
                ).get("response")
                for a in e.get("attendees") or []
                if (a.get("emailAddress") or {}).get("address")
            },
        },
    )


class CalendarConnector:
    source: ClassVar[str] = SOURCE

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]:
        return [
            SubscriptionSpec(
                resource=f"users/{principal.aad_object_id}/events",
                change_types="created,updated,deleted",
            )
        ]

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        state = await ctx.db.scalar(
            select(SyncState).where(
                SyncState.principal_id == ctx.principal.id,
                SyncState.source == SOURCE,
                SyncState.resource_key == RESOURCE_KEY,
            )
        )
        if state is None:
            state = SyncState(
                principal_id=ctx.principal.id, source=SOURCE, resource_key=RESOURCE_KEY
            )
            ctx.db.add(state)
        await ctx.db.commit()
        return [state]

    @staticmethod
    def _window_needs_reset(checkpoint: dict[str, Any], now: datetime) -> bool:
        end = checkpoint.get("window_end")
        if not end:
            return True
        remaining = datetime.fromisoformat(end) - now
        return remaining < timedelta(days=get_settings().calendar_future_days / 2)

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        try:
            return await self._sync(ctx, state)
        except GraphError as exc:
            if exc.status == 410:
                log.warning("calendar delta token expired; restarting window")
                state.delta_link = None
                state.backfill_checkpoint = {}
                await ctx.db.commit()
                return await self._sync(ctx, state)
            raise

    async def _sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        settings = get_settings()
        now = datetime.now(timezone.utc)
        checkpoint = dict(state.backfill_checkpoint or {})
        if not checkpoint.get("next_link") and self._window_needs_reset(checkpoint, now):
            # The delta token is bound to its window; roll the window forward periodically.
            state.delta_link = None
            checkpoint = {
                "window_start": (now - timedelta(days=settings.calendar_past_days)).isoformat(),
                "window_end": (now + timedelta(days=settings.calendar_future_days)).isoformat(),
            }
        params: dict[str, str] | None = None
        start = checkpoint.get("next_link") or state.delta_link
        if not start:
            start = f"{user_path(ctx.principal)}/calendarView/delta"
            params = {
                "startDateTime": graph_ts(datetime.fromisoformat(checkpoint["window_start"])),
                "endDateTime": graph_ts(datetime.fromisoformat(checkpoint["window_end"])),
            }

        stats = SyncStats()
        async for page in ctx.graph.delta_pages(start, params=params, headers={"Prefer": PREFER}):
            live = [e for e in page.items if "@removed" not in e]
            removed = [e["id"] for e in page.items if "@removed" in e]
            page_stats = await ctx.pipeline.upsert([normalize_event(e) for e in live])
            page_stats.deleted = await ctx.pipeline.mark_deleted(SOURCE, removed)
            page_stats.pages = 1
            stats.add(page_stats)
            checkpoint["next_link"] = page.next_link
            if page.delta_link:
                state.delta_link = page.delta_link
                checkpoint.pop("next_link", None)
            state.backfill_checkpoint = checkpoint
            state.last_synced_at = now
            state.last_error = None
            await ctx.pipeline.commit()
        return stats


register(CalendarConnector())
