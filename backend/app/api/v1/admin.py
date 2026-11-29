"""Admin API: manage who may use the application.

Only principals with role `admin` (and an active grant) can call these endpoints. Every change
is audited. Bootstrap admins (ADMIN_EMAILS) cannot be suspended or demoted here, and the last
active admin cannot be removed, so the organisation can never lock itself out.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.api.deps import CurrentSession, DbDep, RedisDep, SettingsDep
from app.audit.writer import write_audit
from app.auth.access import (
    active_admin_count,
    is_bootstrap_admin,
    new_grant,
    normalise,
    suspend_access,
)
from app.auth.passwords import WeakPassword, clear_failures, hash_password
from app.auth.sessions import revoke_all_sessions
from app.db.models import AccessGrant, AuditLog, Device, Principal

router = APIRouter(prefix="/admin", tags=["admin"])
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


async def require_admin(session: CurrentSession, db: DbDep) -> Principal:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    grant = await db.scalar(
        select(AccessGrant).where(AccessGrant.email == normalise(principal.email))
    )
    if (
        principal.role != "admin"
        or grant is None
        or grant.status != "active"
        or grant.role != "admin"
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin only")
    return principal


AdminDep = Annotated[Principal, Depends(require_admin)]


def _view(
    g: AccessGrant, p: Principal | None, inviter: str | None, devices: int, bootstrap: bool
) -> dict[str, Any]:
    return {
        "id": str(g.id),
        "email": g.email,
        "role": g.role,
        "status": g.status,
        "source": g.source,
        "note": g.note,
        "bootstrap": bootstrap,
        "invited_by": inviter,
        "created_at": g.created_at.isoformat(),
        "last_login_at": g.last_login_at.isoformat() if g.last_login_at else None,
        "name": p.display_name if p else None,
        "principal_id": str(p.id) if p else None,
        "active_devices": devices,
        "has_password": g.password_hash is not None,
    }


async def _one(db: DbDep, settings: SettingsDep, grant: AccessGrant) -> dict[str, Any]:
    p = await db.get(Principal, grant.principal_id) if grant.principal_id else None
    inviter = await db.get(Principal, grant.invited_by) if grant.invited_by else None
    devices = 0
    if p is not None:
        devices = int(
            await db.scalar(
                select(func.count())
                .select_from(Device)
                .where(Device.principal_id == p.id, Device.status == "active")
            )
            or 0
        )
    return _view(
        grant,
        p,
        inviter.email if inviter else None,
        devices,
        is_bootstrap_admin(settings, grant.email),
    )


@router.get("/users")
async def list_users(admin: AdminDep, db: DbDep, settings: SettingsDep) -> dict[str, Any]:
    inviter = aliased(Principal)
    device_counts = (
        select(Device.principal_id, func.count().label("n"))
        .where(Device.status == "active")
        .group_by(Device.principal_id)
        .subquery()
    )
    rows = await db.execute(
        select(AccessGrant, Principal, inviter.email, func.coalesce(device_counts.c.n, 0))
        .outerjoin(Principal, Principal.id == AccessGrant.principal_id)
        .outerjoin(inviter, inviter.id == AccessGrant.invited_by)
        .outerjoin(device_counts, device_counts.c.principal_id == AccessGrant.principal_id)
        .order_by(AccessGrant.status, AccessGrant.email)
    )
    return {
        "users": [
            _view(g, p, inv, int(n), is_bootstrap_admin(settings, g.email)) for g, p, inv, n in rows
        ],
        "me": str(admin.id),
    }


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["admin", "member"] = "member"
    note: str | None = Field(default=None, max_length=300)
    # Initial password for password sign-in (the admin shares it; the user changes it).
    password: str | None = Field(default=None, max_length=128)


def _hash_or_422(password: str) -> str:
    try:
        return hash_password(password)
    except WeakPassword as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"password: {exc}") from exc


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def invite(
    body: InviteIn, admin: AdminDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    email = normalise(body.email)
    if not EMAIL.match(email):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid email address")
    if await db.scalar(select(AccessGrant.id).where(AccessGrant.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "this person already has an access entry")
    grant = new_grant(email, body.role, body.note, admin)
    if body.password:
        grant.password_hash = _hash_or_422(body.password)
        grant.password_changed_at = func.now()
    db.add(grant)
    await db.flush()
    await write_audit(
        db,
        action="admin.access_invited",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=email,
        details={"role": body.role, "password_set": bool(body.password)},
    )
    await db.commit()
    await db.refresh(grant)
    return await _one(db, settings, grant)


class UserPatch(BaseModel):
    role: Literal["admin", "member"] | None = None
    status: Literal["active", "suspended"] | None = None
    note: str | None = Field(default=None, max_length=300)
    # Set or reset this person's password; their other sessions are signed out.
    password: str | None = Field(default=None, max_length=128)


@router.patch("/users/{grant_id}")
async def update_user(
    grant_id: uuid.UUID,
    body: UserPatch,
    admin: AdminDep,
    db: DbDep,
    redis: RedisDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    is_self = grant.principal_id == admin.id
    bootstrap = is_bootstrap_admin(settings, grant.email)
    removing_admin = grant.role == "admin" and (body.role == "member" or body.status == "suspended")
    if removing_admin and bootstrap:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "bootstrap admins (ADMIN_EMAILS) can only be changed in the server configuration",
        )
    if removing_admin and is_self:
        raise HTTPException(status.HTTP_409_CONFLICT, "you can't remove your own admin access")
    if removing_admin and await active_admin_count(db) <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "at least one admin must remain")
    if body.status == "suspended" and is_self:
        raise HTTPException(status.HTTP_409_CONFLICT, "you can't suspend yourself")

    changes: dict[str, Any] = {}
    effects: dict[str, int] = {}
    if body.note is not None:
        grant.note = body.note
        changes["note"] = True
    if body.role and body.role != grant.role:
        changes["role"] = [grant.role, body.role]
        grant.role = body.role
        if grant.principal_id:
            principal = await db.get(Principal, grant.principal_id)
            if principal is not None:
                principal.role = body.role
            # Sessions carry the role they were opened with; make them sign in again.
            effects["sessions"] = await revoke_all_sessions(redis, grant.principal_id)
    if body.password:
        if is_self:
            raise HTTPException(status.HTTP_409_CONFLICT, "change your own password under Settings")
        grant.password_hash = _hash_or_422(body.password)
        grant.password_changed_at = func.now()
        changes["password"] = "reset"  # noqa: S105 (audit label, not a secret)
        if grant.principal_id:
            effects["sessions"] = await revoke_all_sessions(redis, grant.principal_id)
        await clear_failures(redis, grant.email)
    if body.status == "suspended" and grant.status != "suspended":
        changes["status"] = [grant.status, "suspended"]
        effects = await suspend_access(db, redis, grant, actor=admin)
    elif body.status == "active" and grant.status == "suspended":
        changes["status"] = ["suspended", "active" if grant.last_login_at else "invited"]
        grant.status = "active" if grant.last_login_at else "invited"
    if changes:
        await write_audit(
            db,
            action="admin.access_updated",
            actor_type="user",
            actor_id=str(admin.id),
            principal_id=admin.id,
            target=grant.email,
            details={"changes": changes, **effects},
        )
    await db.commit()
    await db.refresh(grant)
    return {**(await _one(db, settings, grant)), "effects": effects}


@router.delete("/users/{grant_id}")
async def delete_invite(grant_id: uuid.UUID, admin: AdminDep, db: DbDep) -> dict[str, str]:
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if grant.status != "invited":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "this person has signed in; suspend them instead"
        )
    await write_audit(
        db,
        action="admin.invite_withdrawn",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=grant.email,
    )
    await db.delete(grant)
    await db.commit()
    return {"status": "deleted"}


@router.get("/audit")
async def audit(
    admin: AdminDep,
    db: DbDep,
    limit: int = Query(default=100, ge=1, le=500),
    scope: Literal["access", "all"] = "access",
) -> dict[str, Any]:
    stmt = select(AuditLog, Principal.email).outerjoin(
        Principal, Principal.id == AuditLog.principal_id
    )
    if scope == "access":
        stmt = stmt.where(
            AuditLog.action.like("admin.%")
            | AuditLog.action.in_(
                ["auth.sign_in", "device.paired", "device.revoked", "task.stop_all"]
            )
        )
    rows = await db.execute(stmt.order_by(AuditLog.id.desc()).limit(limit))
    return {
        "events": [
            {
                "id": e.id,
                "ts": e.ts.isoformat(),
                "action": e.action,
                "actor_type": e.actor_type,
                "user": email,
                "target": e.target,
                "details": e.details,
            }
            for e, email in rows
        ]
    }
