from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification

log = logging.getLogger(__name__)


async def notify(
    db: AsyncSession,
    principal_id: uuid.UUID,
    *,
    kind: str,
    title: str,
    body: str | None = None,
    link: str | None = None,
    item_id: uuid.UUID | None = None,
    dedupe_key: str | None = None,
) -> None:
    """Create a dashboard notification; `dedupe_key` makes repeated triggers a no-op."""
    stmt = (
        insert(Notification)
        .values(
            id=uuid.uuid4(),
            principal_id=principal_id,
            kind=kind,
            title=title[:300],
            body=body,
            link=link,
            item_id=item_id,
            dedupe_key=dedupe_key,
        )
        .on_conflict_do_nothing(index_elements=[Notification.principal_id, Notification.dedupe_key])
        .returning(Notification.id, Notification.created_at)
    )
    row = (await db.execute(stmt)).first()
    if row is None:  # duplicate (dedupe_key): already announced
        return
    await _announce(
        db,
        principal_id,
        {
            "id": str(row.id),
            "kind": kind,
            "title": title[:300],
            "body": body,
            "link": link,
            "created_at": row.created_at.isoformat(),
        },
    )


async def _announce(db: AsyncSession, principal_id: uuid.UUID, data: dict[str, Any]) -> None:
    """Push it live: a toast in open apps, and a native alert on paired desktops."""
    from sqlalchemy import select

    from app.core.redis import get_redis
    from app.db.models import Device
    from app.realtime.bus import publish_device, publish_user

    redis = get_redis()
    try:
        await publish_user(redis, principal_id, "notification", data)
        devices = await db.scalars(
            select(Device.id).where(
                Device.principal_id == principal_id,
                Device.status == "active",
                Device.kind == "desktop",
            )
        )
        for device_id in devices:
            await publish_device(redis, device_id, {"type": "notify", **data})
    except Exception:  # noqa: BLE001 - alerts are best effort; the bell still has it
        log.warning("could not push notification live", exc_info=True)
    finally:
        await redis.aclose()
