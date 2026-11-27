from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification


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
    )
    await db.execute(stmt)
