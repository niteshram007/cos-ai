"""One-off repair (2026-12-18): file uploaded Teams/Zoom recordings under their own call.

Before the fix in ca0aa20, an upload was dated at its upload time and attached to the calendar
meeting going on then. For each recording id given: date it from its file name, find its own
calendar meeting at that time or give it its own entry, move the transcript there (re-saved
through the ingestion pipeline so search shows the new title and time), unlink it from the
wrong meeting (back to "pending" when it has no other transcript) and audit it.

Usage: python refile_uploads.py [--apply] <recording id>...   (default: dry run, rolls back)
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from typing import Any

from app.audit.writer import write_audit
from app.connectors.base import NormalizedItem
from app.db.models import Meeting, Principal, SourceItem
from app.ingestion.service import make_pipeline
from app.recordings import service
from sqlalchemy import func, update


async def refile(db: Any, rid: uuid.UUID, enqueue: Any, apply: bool) -> dict[str, Any]:
    rec = await service.lock(db, rid)
    assert rec is not None and rec.origin == "upload" and rec.status == "done", (
        "not a done upload"
    )
    assert rec.transcript_item_id and rec.meeting_id, "no transcript or meeting"
    start = service.upload_time_from_name(rec.title or "")
    assert start is not None, "no date in the file name"
    item = await db.get(SourceItem, rec.transcript_item_id)
    assert item is not None and item.source == "transcript"
    length = (item.ends_at or item.occurred_at) - item.occurred_at
    end = start + length
    old = await db.get(Meeting, rec.meeting_id)
    old_event = await db.get(SourceItem, old.calendar_item_id) if old else None

    rec.started_at = start
    event = await service.find_calendar_event(db, rec.principal_id, start, end)
    if event is None:
        event = await service._adhoc_event(db, rec, end)
    new = await service._meeting_for(db, rec.principal_id, event.id)
    assert old is None or new.id != old.id, "already in the right meeting"

    if old is not None:
        await db.execute(
            update(Meeting)
            .where(Meeting.id == old.id)
            .values(
                transcript_item_ids=func.array_remove(
                    Meeting.transcript_item_ids, item.id
                )
            )
        )
        await db.refresh(old)
        if not old.transcript_item_ids:
            old.transcript_status = "pending"

    principal = await db.get(Principal, rec.principal_id)
    pipeline = make_pipeline(db, principal, enqueue)
    external_id = f"recording:{rec.id}"
    await pipeline.upsert(
        [
            NormalizedItem(
                source="transcript",
                external_id=external_id,
                occurred_at=start,
                ends_at=end,
                thread_id=external_id,
                subject=f"Transcript: {event.subject or 'conversation'}",
                body_text=item.body_text,
                extra={**(item.extra or {}), "calendar_item_id": str(event.id)},
            )
        ]
    )
    await db.refresh(item)
    assert item.occurred_at == start, "transcript not updated in place"
    await db.execute(
        update(Meeting)
        .where(Meeting.id == new.id, ~Meeting.transcript_item_ids.any(item.id))
        .values(
            transcript_item_ids=func.array_append(Meeting.transcript_item_ids, item.id)
        )
    )
    await db.execute(
        update(Meeting)
        .where(Meeting.id == new.id)
        .values(transcript_status="available")
    )
    rec.meeting_id = new.id
    result = {
        "recording": str(rec.id),
        "started_at": start.isoformat(),
        "from": old_event.subject if old_event else None,
        "to": event.subject,
        "to_source": event.source,
        "transcript_item": str(item.id),
    }
    await write_audit(
        db,
        action="recording.refiled",
        actor_type="system",
        actor_id="repair:2026-12-18-upload-filing",
        principal_id=rec.principal_id,
        target=str(rec.id),
        details={
            "from_meeting": str(old.id) if old else None,
            "to_meeting": str(new.id),
        },
    )
    if apply:
        await pipeline.commit()
    else:
        await db.rollback()
    return result


async def main(args: list[str]) -> None:
    from app.db.session import get_sessionmaker
    from app.workers.tasks import on_items_changed

    apply = "--apply" in args
    ids = [uuid.UUID(a) for a in args if a != "--apply"]
    for rid in ids:
        async with get_sessionmaker()() as db:
            print(
                ("APPLIED " if apply else "DRY RUN ")
                + str(await refile(db, rid, on_items_changed, apply))
            )


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
