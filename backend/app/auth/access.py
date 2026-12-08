"""Application access control.

The `access_grants` table is the source of truth for who may sign in:
- Admins invite people by email on the Admin page (status `invited` until their first sign-in).
- `ADMIN_EMAILS` are bootstrap administrators: always allowed and admin, and they cannot be
  suspended or demoted in the UI, so access can always be recovered.
- `ALLOWED_USER_EMAILS` / `ALLOWED_USER_OIDS` (the earlier env allowlist) still work. Such users
  get a member grant on first sign-in, which admins can then manage.
- A suspended grant blocks sign-in, whatever any env list says (bootstrap admins excepted).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.writer import write_audit
from app.auth.principals import upsert_principal
from app.auth.sessions import revoke_all_sessions
from app.core.config import Settings
from app.db.models import AccessGrant, Device, Principal
from app.devices.service import revoke_device

ROLES = {"admin", "member"}


def normalise(email: str | None) -> str:
    return (email or "").strip().lower()


def is_bootstrap_admin(settings: Settings, email: str | None) -> bool:
    return normalise(email) in {normalise(e) for e in settings.admin_emails}


def _env_allowed(settings: Settings, oid: str | None, email: str | None) -> bool:
    if oid and oid in settings.allowed_user_oids:
        return True
    return normalise(email) in {normalise(e) for e in settings.allowed_user_emails}


def _open_dev(settings: Settings) -> bool:
    nothing_configured = not (
        settings.admin_emails or settings.allowed_user_emails or settings.allowed_user_oids
    )
    return nothing_configured and settings.app_env in ("local", "test")


async def check_sign_in(
    db: AsyncSession, settings: Settings, *, oid: str | None, email: str | None
) -> AccessGrant | None:
    """Return the (updated) grant if this identity may sign in, else None. Caller commits."""
    address = normalise(email)
    if not address:
        return None
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == address))
    bootstrap = is_bootstrap_admin(settings, address)
    if grant is not None and grant.status == "suspended" and not bootstrap:
        return None
    if grant is None:
        if not (bootstrap or _env_allowed(settings, oid, address) or _open_dev(settings)):
            return None
        grant = AccessGrant(
            email=address,
            role="admin" if bootstrap or _open_dev(settings) else "member",
            status="active",
            source="config",
        )
        db.add(grant)
    if bootstrap:
        grant.role, grant.status = "admin", "active"
    if grant.status == "invited":
        grant.status = "active"
    grant.last_login_at = datetime.now(timezone.utc)
    await db.flush()
    return grant


async def active_admin_count(db: AsyncSession) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(AccessGrant)
            .where(AccessGrant.role == "admin", AccessGrant.status.in_(["active", "invited"]))
        )
        or 0
    )


async def suspend_access(
    db: AsyncSession, redis: Redis, grant: AccessGrant, *, actor: Principal
) -> dict[str, int]:
    """Block sign-in and cut off everything already running for this person, immediately."""
    from app.taskengine.service import TaskService

    grant.status = "suspended"
    sessions = devices = paused = 0
    principal = await db.get(Principal, grant.principal_id) if grant.principal_id else None
    if principal is not None:
        sessions = await revoke_all_sessions(redis, principal.id)
        for device in await db.scalars(
            select(Device).where(Device.principal_id == principal.id, Device.status == "active")
        ):
            await revoke_device(db, redis, device, actor_id=str(actor.id))
            devices += 1
        paused = await TaskService(db, redis, None).stop_all(
            principal.id, reason="access suspended"
        )
        from app.integrations.tokens import revoke_all

        await revoke_all(db, principal.id)  # API tokens and webhooks stop at once
    await write_audit(
        db,
        action="admin.access_suspended",
        actor_type="user",
        actor_id=str(actor.id),
        principal_id=actor.id,
        target=grant.email,
        details={"sessions": sessions, "devices": devices, "tasks_paused": paused},
    )
    return {"sessions": sessions, "devices": devices, "tasks_paused": paused}


def new_grant(email: str, role: str, note: str | None, actor: Principal) -> AccessGrant:
    return AccessGrant(
        id=uuid.uuid4(),
        email=normalise(email),
        role=role,
        status="invited",
        source="admin",
        note=note,
        invited_by=actor.id,
    )


# Paths a member may call from a browser session when DESKTOP_ONLY_MEMBERS is on: enough to sign
# in and out, see who they are, and (for Microsoft-only users) get a pairing code.
BROWSER_MEMBER_PATHS = ("/api/v1/auth/", "/api/v1/devices/pairing-codes")


def client_allowed(
    settings: Settings, session_device_id: str | None, admin: bool, path: str
) -> bool:
    if not settings.desktop_only_members or admin or session_device_id:
        return True
    return path.startswith(BROWSER_MEMBER_PATHS)


async def local_principal(db: AsyncSession, grant: AccessGrant, email: str) -> Principal:
    """The person's existing principal (Microsoft, password or link sign-in), else a local one.

    A later Microsoft sign-in creates the person's Microsoft principal and moves the grant to
    it; test data made under the local principal stays with that one."""
    if grant.principal_id:
        existing = await db.get(Principal, grant.principal_id)
        if existing is not None:
            return existing
    existing = await db.scalar(
        select(Principal)
        .where(func.lower(Principal.email) == normalise(email))
        .order_by(Principal.last_login_at.desc().nulls_last())
        .limit(1)
    )
    if existing is not None:
        return existing
    return await upsert_principal(
        db,
        tenant_id="local",
        aad_object_id=f"local:{normalise(email)}",
        email=normalise(email),
        display_name=email.split("@")[0],
    )
