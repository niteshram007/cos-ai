from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Principal


async def upsert_principal(
    db: AsyncSession, *, tenant_id: str, aad_object_id: str, email: str, display_name: str | None
) -> Principal:
    now = datetime.now(timezone.utc)
    stmt = (
        insert(Principal)
        .values(
            tenant_id=tenant_id,
            aad_object_id=aad_object_id,
            email=email,
            display_name=display_name,
            last_login_at=now,
        )
        .on_conflict_do_update(
            index_elements=[Principal.aad_object_id],
            set_={"email": email, "display_name": display_name, "last_login_at": now},
        )
        .returning(Principal)
    )
    return (await db.execute(stmt)).scalar_one()
