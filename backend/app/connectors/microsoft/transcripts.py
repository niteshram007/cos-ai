"""Teams meeting transcripts, linked to calendar events.

For recently ended calendar events with a Teams join link, resolve the online meeting, list its
transcripts and ingest new ones as `transcript` items (VTT parsed into speaker turns). Progress
per meeting lives in the `meetings` table so calendar re-syncs never lose it.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import ClassVar

from sqlalchemy import func, select

from app.connectors.base import (
    NormalizedItem,
    PersonRef,
    SubscriptionSpec,
    SyncContext,
    SyncStats,
    register,
)
from app.connectors.microsoft.common import parse_graph_datetime, user_path
from app.connectors.microsoft.graph_client import GraphError
from app.core.config import get_settings
from app.db.models import Meeting, Person, Principal, SourceItem, SyncState

log = logging.getLogger(__name__)

SOURCE = "transcript"
RESOURCE_KEY = "onlineMeetings"
RECHECK_MINUTES = 15
# Microsoft 365 lets a Teams administrator turn off Graph access to transcripts for the whole
# organisation (403 "Graph API access to transcripts is disabled for this tenant"; nothing on the
# request side can get around it). Then every meeting gets the same answer: say so once (shown in
# Settings) and look again now and then, so transcripts arrive by themselves once it's turned on.
TENANT_OFF = (
    "Teams transcripts are turned off for your organisation's Microsoft 365 (a Teams "
    "administrator setting). Checked again every few hours."
)
TENANT_RECHECK = timedelta(hours=6)
_CUE_TIME = re.compile(r"^(\d+:)?\d{1,2}:\d{2}\.\d{3}\s+-->\s+")
_VOICE = re.compile(r"<v\s+([^>]+)>(.*?)(?:</v>|$)", re.S)


@dataclass
class Turn:
    speaker: str | None
    start_seconds: int
    text: str


def tenant_blocked(exc: GraphError) -> bool:
    text = f"{exc.code} {exc.message}".lower()
    return exc.status == 403 and (
        "graphaccesstotranscriptsdisabled" in text or "disabled for this tenant" in text
    )


def _seconds(stamp: str) -> int:
    parts = stamp.split(".")[0].split(":")
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def parse_vtt(vtt: str) -> list[Turn]:
    """Parse WebVTT (Teams uses `<v Speaker>text</v>` voice tags) into speaker turns, merging
    consecutive cues from the same speaker."""
    turns: list[Turn] = []
    lines = vtt.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if _CUE_TIME.match(line):
            start = _seconds(line.split("-->")[0].strip())
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip():
                text_lines.append(lines[i].strip())
                i += 1
            raw = " ".join(text_lines)
            m = _VOICE.search(raw)
            speaker = m.group(1).strip() if m else None
            text = re.sub(r"<[^>]+>", "", m.group(2) if m else raw).strip()
            if not text:
                continue
            if turns and turns[-1].speaker == speaker:
                turns[-1].text = f"{turns[-1].text} {text}"
            else:
                turns.append(Turn(speaker=speaker, start_seconds=start, text=text))
        else:
            i += 1
    return turns


def render_turns(turns: list[Turn]) -> str:
    def ts(s: int) -> str:
        return (
            f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}"
            if s >= 3600
            else f"{s // 60:02d}:{s % 60:02d}"
        )

    return "\n".join(f"[{ts(t.start_seconds)}] {t.speaker or 'Unknown'}: {t.text}" for t in turns)


class TranscriptConnector:
    source: ClassVar[str] = SOURCE

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]:
        if not get_settings().transcripts_enabled:
            return []
        # Needs OnlineMeetingTranscript.Read.All + a Teams application access policy for the CEO.
        return [
            SubscriptionSpec(
                resource=f"users/{principal.aad_object_id}/onlineMeetings/getAllTranscripts",
                change_types="created",
            )
        ]

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        if not get_settings().transcripts_enabled:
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

    async def _candidates(
        self, ctx: SyncContext, now: datetime
    ) -> list[tuple[SourceItem, Meeting | None]]:
        settings = get_settings()
        rows = await ctx.db.execute(
            select(SourceItem, Meeting)
            .outerjoin(Meeting, Meeting.calendar_item_id == SourceItem.id)
            .where(
                SourceItem.principal_id == ctx.principal.id,
                SourceItem.source == "calendar",
                SourceItem.is_deleted.is_(False),
                SourceItem.extra["join_url"].astext.is_not(None),
                func.coalesce(SourceItem.extra["is_cancelled"].astext, "false") != "true",
                SourceItem.ends_at <= now - timedelta(minutes=5),
                SourceItem.ends_at >= now - timedelta(days=settings.transcript_lookback_days),
            )
            .order_by(SourceItem.ends_at.desc())
        )
        out = []
        for event, meeting in rows:
            if meeting and meeting.transcript_status in ("none", "not_online"):
                continue
            if meeting and meeting.transcript_status == "available":
                # "available" may come from a desktop recording only: keep looking for the Teams
                # transcript (it has real speaker names) until it arrives or we give up.
                ended = event.ends_at or event.occurred_at
                if await self._has_teams_transcript(ctx, meeting) or now - ended > timedelta(
                    hours=settings.transcript_give_up_hours
                ):
                    continue
            if (
                meeting
                and meeting.last_checked_at
                and meeting.last_checked_at > now - timedelta(minutes=RECHECK_MINUTES)
            ):
                continue
            out.append((event, meeting))
        return out

    @staticmethod
    async def _has_teams_transcript(ctx: SyncContext, meeting: Meeting) -> bool:
        if not meeting.transcript_item_ids:
            return False
        found = await ctx.db.scalar(
            select(func.count())
            .select_from(SourceItem)
            .where(
                SourceItem.id.in_(meeting.transcript_item_ids),
                ~SourceItem.external_id.startswith("recording:"),
            )
        )
        return bool(found)

    @staticmethod
    def _set_status(meeting: Meeting, status: str) -> None:
        """Never downgrade a meeting that already has a transcript (e.g. a desktop recording)."""
        if meeting.transcript_item_ids and meeting.transcript_status == "available":
            return
        meeting.transcript_status = status

    async def _online_meeting_id(self, ctx: SyncContext, join_url: str) -> str | None:
        escaped = join_url.replace("'", "''")
        data = await ctx.graph.get_json(
            f"{user_path(ctx.principal)}/onlineMeetings",
            params={"$filter": f"JoinWebUrl eq '{escaped}'"},
        )
        values = data.get("value") or []
        return values[0]["id"] if values else None

    async def _speaker_refs(
        self, ctx: SyncContext, event: SourceItem, turns: list[Turn]
    ) -> list[PersonRef]:
        people = list(
            await ctx.db.scalars(select(Person).where(Person.id.in_(event.participant_person_ids)))
        )
        by_name = {(p.display_name or "").strip().lower(): p for p in people if p.display_name}
        refs: dict[str, PersonRef] = {}
        for t in turns:
            if not t.speaker or t.speaker in refs:
                continue
            p = by_name.get(t.speaker.strip().lower())
            if p and (p.emails or p.aad_object_id):
                refs[t.speaker] = PersonRef(
                    email=p.emails[0] if p.emails else None,
                    name=t.speaker,
                    role="speaker",
                    aad_id=p.aad_object_id,
                )
        return list(refs.values())

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        settings = get_settings()
        now = datetime.now(timezone.utc)
        stats = SyncStats()
        if (
            state.last_error == TENANT_OFF
            and state.last_synced_at
            and now - state.last_synced_at < TENANT_RECHECK
        ):
            return stats
        for event, meeting in await self._candidates(ctx, now):
            if meeting is None:
                meeting = Meeting(principal_id=ctx.principal.id, calendar_item_id=event.id)
                ctx.db.add(meeting)
            meeting.last_checked_at = now
            try:
                if not meeting.online_meeting_id:
                    meeting.online_meeting_id = await self._online_meeting_id(
                        ctx, str(event.extra.get("join_url"))
                    )
                    if not meeting.online_meeting_id:
                        self._set_status(meeting, "not_online")
                        await ctx.db.commit()
                        continue
                listing = await ctx.graph.get_json(
                    f"{user_path(ctx.principal)}/onlineMeetings/{meeting.online_meeting_id}/transcripts"
                )
            except GraphError as exc:
                if tenant_blocked(exc):
                    # Same answer for every meeting: leave them as they are and stop until later.
                    log.info("teams transcripts are turned off for the tenant")
                    state.delta_link = state.delta_link or "scan"
                    state.last_synced_at = now
                    state.last_error = TENANT_OFF
                    await ctx.db.commit()
                    return stats
                log.info("transcript lookup failed", extra={"status": exc.status, "code": exc.code})
                self._set_status(meeting, "error" if exc.status not in (403, 404) else "pending")
                await ctx.db.commit()
                continue

            transcripts = listing.get("value") or []
            if not transcripts:
                ended = event.ends_at or event.occurred_at
                if now - ended > timedelta(hours=settings.transcript_give_up_hours):
                    self._set_status(meeting, "none")
                await ctx.db.commit()
                continue

            items: list[NormalizedItem] = []
            for t in transcripts:
                resp = await ctx.graph.request(
                    "GET",
                    f"{user_path(ctx.principal)}/onlineMeetings/{meeting.online_meeting_id}"
                    f"/transcripts/{t['id']}/content",
                    params={"$format": "text/vtt"},
                )
                turns = parse_vtt(resp.text)
                if not turns:
                    continue
                items.append(
                    NormalizedItem(
                        source=SOURCE,
                        external_id=f"{meeting.online_meeting_id}:{t['id']}",
                        occurred_at=event.occurred_at,
                        ends_at=event.ends_at,
                        thread_id=meeting.online_meeting_id,
                        subject=f"Transcript: {event.subject or 'meeting'}",
                        body_text=render_turns(turns),
                        web_link=event.web_link,
                        people=await self._speaker_refs(ctx, event, turns),
                        extra={
                            "calendar_item_id": str(event.id),
                            "transcript_id": t["id"],
                            "created": str(parse_graph_datetime(t.get("createdDateTime")) or ""),
                            "speakers": sorted({x.speaker for x in turns if x.speaker}),
                        },
                    )
                )
            page_stats = await ctx.pipeline.upsert(items)
            page_stats.pages = 1
            stats.add(page_stats)
            ids = list(
                await ctx.db.scalars(
                    select(SourceItem.id).where(
                        SourceItem.principal_id == ctx.principal.id,
                        SourceItem.source == SOURCE,
                        SourceItem.external_id.in_([i.external_id for i in items]),
                    )
                )
            )
            meeting.transcript_item_ids = sorted(
                set(meeting.transcript_item_ids) | set(ids), key=str
            )
            meeting.transcript_status = "available" if ids else meeting.transcript_status
            await ctx.pipeline.commit()

        state.delta_link = state.delta_link or "scan"
        state.last_synced_at = now
        state.last_error = None
        await ctx.db.commit()
        return stats


register(TranscriptConnector())
