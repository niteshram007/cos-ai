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


async def adopt_local_principal(
    db: AsyncSession, *, email: str, tenant_id: str, aad_object_id: str
) -> Principal | None:
    """Someone who first signed in with a password or link (a local principal) now signs in with
    Microsoft: give their existing principal the Microsoft identity, so memory, chats, tasks and
    devices stay theirs instead of a second account being created."""
    from sqlalchemy import func, select

    if await db.scalar(select(Principal.id).where(Principal.aad_object_id == aad_object_id)):
        return None  # already known by its Microsoft identity
    local = await db.scalar(
        select(Principal)
        .where(
            func.lower(Principal.email) == email.strip().lower(),
            Principal.aad_object_id.like("local:%"),
        )
        .limit(1)
    )
    if local is not None:
        local.tenant_id = tenant_id
        local.aad_object_id = aad_object_id
        await db.flush()
    return local
