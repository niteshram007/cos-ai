"""Teams call records (metadata only: who, when, how long, modality).

Call content is not available from Graph for ordinary calls; meeting transcripts come from the
transcript connector. Requires application permission CallRecords.Read.All, so this connector
only runs in GRAPH_SYNC_AUTH=app mode. The tenant-wide record list is filtered to calls the
principal took part in.
"""

from __future__ import annotations

import logging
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
from app.connectors.microsoft.common import graph_ts, parse_graph_datetime
from app.core.config import get_settings
from app.db.models import Principal, SyncState

log = logging.getLogger(__name__)

SOURCE = "call"
RESOURCE_KEY = "callRecords"


def _enabled() -> bool:
    s = get_settings()
    return s.call_records_enabled and s.graph_sync_auth == "app"


def _identity(identity_set: dict[str, Any] | None) -> tuple[str | None, str | None]:
    user = (identity_set or {}).get("user") or {}
    return ((user.get("id") or "").lower() or None, user.get("displayName"))


def normalize_call(record: dict[str, Any], principal_oid: str) -> NormalizedItem | None:
    organizer = record.get("organizer_v2") or record.get("organizer")
    participants = record.get("participants_v2") or record.get("participants") or []
    identities = [_identity(organizer)] + [_identity(p.get("identity") or p) for p in participants]
    ids = {i for i, _ in identities if i}
    if principal_oid.lower() not in ids:
        return None
    start = parse_graph_datetime(record.get("startDateTime"))
    end = parse_graph_datetime(record.get("endDateTime"))
    if start is None:
        return None
    others = [
        name or "unknown" for uid, name in identities[1:] if uid and uid != principal_oid.lower()
    ]
    minutes = round((end - start).total_seconds() / 60) if end else None
    kind = "Group call" if record.get("type") == "groupCall" else "Call"
    people: list[PersonRef] = []
    org_id, org_name = identities[0]
    if org_id:
        people.append(PersonRef(email=None, name=org_name, role="organizer", aad_id=org_id))
    for uid, name in identities[1:]:
        if uid and uid != org_id:
            people.append(PersonRef(email=None, name=name, role="attendee", aad_id=uid))
    modalities = record.get("modalities") or []
    return NormalizedItem(
        source=SOURCE,
        external_id=record["id"],
        occurred_at=start,
        ends_at=end,
        subject=f"{kind} with {', '.join(sorted(set(others))[:6]) or 'unknown'}",
        body_text=f"{kind}; modalities: {', '.join(modalities) or 'unknown'}; "
        f"duration: {minutes if minutes is not None else '?'} min.",
        web_link=record.get("joinWebUrl"),
        people=people,
        extra={"type": record.get("type"), "modalities": modalities, "duration_minutes": minutes},
    )


class CallRecordConnector:
    source: ClassVar[str] = SOURCE

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]:
        if not _enabled():
            return []
        return [SubscriptionSpec(resource="communications/callRecords", change_types="created")]

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        if not _enabled():
            return []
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

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        now = datetime.now(timezone.utc)
        checkpoint = dict(state.backfill_checkpoint or {})
        since = parse_graph_datetime(checkpoint.get("watermark")) or (
            now - timedelta(days=get_settings().call_records_lookback_days)
        )
        stats = SyncStats()
        items: list[NormalizedItem] = []
        newest = since
        # Verify against the current Graph docs: list callRecords with a startDateTime filter.
        async for record in ctx.graph.iter_pages(
            "/communications/callRecords",
            params={"$filter": f"startDateTime ge {graph_ts(since)}"},
        ):
            start = parse_graph_datetime(record.get("startDateTime"))
            if start and start > newest:
                newest = start
            item = normalize_call(record, ctx.principal.aad_object_id)
            if item:
                items.append(item)
        page_stats = await ctx.pipeline.upsert(items)
        page_stats.pages = 1
        stats.add(page_stats)
        # Records can be finalised a few minutes after the call; overlap the next window.
        checkpoint["watermark"] = (newest - timedelta(minutes=30)).isoformat()
        state.backfill_checkpoint = checkpoint
        state.delta_link = state.delta_link or "watermark"
        state.last_synced_at = now
        state.last_error = None
        await ctx.pipeline.commit()
        return stats


register(CallRecordConnector())
