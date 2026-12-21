"""Admin API: manage who may use the application.

Only principals with role `admin` (and an active grant) can call these endpoints. Every change
is audited. Bootstrap admins (ADMIN_EMAILS) cannot be suspended or demoted here, and the last
active admin cannot be removed, so the organisation can never lock itself out.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.agent import allowance
from app.api.deps import CurrentSession, DbDep, RecentAuth, RedisDep, SettingsDep
from app.audit.writer import write_audit
from app.auth.access import (
    active_admin_count,
    is_bootstrap_admin,
    new_grant,
    normalise,
    suspend_access,
)
from app.auth.mfa import disable_mfa, mfa_enabled
from app.auth.passwords import WeakPassword, clear_failures, hash_password
from app.auth.sessions import revoke_all_sessions
from app.core import org_settings
from app.db.models import (
    AccessGrant,
    ApiToken,
    AuditLog,
    Conversation,
    ConversationMessage,
    Device,
    Principal,
    Reflection,
    Report,
    Thought,
)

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
    if not session.admin:
        # An admin signed in with Microsoft (or the desktop app) is in the workspace; the admin
        # console needs the admin sign-in: password + authenticator code.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin_sign_in_required")
    return principal


AdminDep = Annotated[Principal, Depends(require_admin)]


async def require_admin_step_up(admin: AdminDep, _recent: RecentAuth) -> Principal:
    """Admin changes also need a sign-in or re-check within STEP_UP_MINUTES."""
    return admin


AdminStepUp = Annotated[Principal, Depends(require_admin_step_up)]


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
        "mfa_enabled": mfa_enabled(g),
        # AI model (app.agent.providers; set with PUT /admin/users/{id}/ai). Keys never leave.
        "ai": {
            "provider": g.ai_provider or "org",
            "endpoint_id": str(g.ai_endpoint_id) if g.ai_endpoint_id else None,
            "has_key": g.ai_api_key is not None,
            "key_hint": g.ai_key_hint,
            "set_by": g.ai_set_by,
            "custom": g.ai_custom if g.ai_provider == "custom" else None,
            # A change the person asked for in Settings, waiting for approval (or None).
            "request": g.ai_request,
        },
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
    # Their AI model from the start (same shape as PUT /admin/users/{id}/ai): their own Claude
    # key, an organisation endpoint, or their own endpoint. Absent = organisation Claude.
    ai: dict[str, Any] | None = None


def _hash_or_422(password: str, email: str | None = None) -> str:
    try:
        return hash_password(password, email=email)
    except WeakPassword as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"password: {exc}") from exc


async def _ai_choice_or_422(raw: dict[str, Any] | None) -> Any:
    """Validate an invite's AI choice before anything is created (a Claude key must work)."""
    if not raw or raw.get("provider") in (None, "org"):
        return None
    from pydantic import ValidationError

    from app.agent.providers import verify_claude_key
    from app.api.v1.ai_settings import AIChoice, _custom_or_422

    try:
        choice = AIChoice.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "AI model: invalid choice"
        ) from exc
    key = (choice.api_key or "").strip()
    if choice.provider == "anthropic":
        if not key:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter their Claude API key")
        if problem := await verify_claude_key(key):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, problem)
    if choice.provider == "custom":
        _custom_or_422(choice)
    return choice


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def invite(
    body: InviteIn, admin: AdminStepUp, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    email = normalise(body.email)
    if not EMAIL.match(email):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid email address")
    if await db.scalar(select(AccessGrant.id).where(AccessGrant.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "this person already has an access entry")
    ai_choice = await _ai_choice_or_422(body.ai)
    grant = new_grant(email, body.role, body.note, admin)
    if body.password:
        grant.password_hash = _hash_or_422(body.password, grant.email)
        grant.password_changed_at = func.now()
    db.add(grant)
    await db.flush()
    if ai_choice is not None:
        from app.api.v1.ai_settings import _apply

        await _apply(db, grant, ai_choice, "admin")
    await write_audit(
        db,
        action="admin.access_invited",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=email,
        details={
            "role": body.role,
            "password_set": bool(body.password),
            "ai_provider": ai_choice.provider if ai_choice is not None else "org",
        },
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
    # Remove this person's two-step verification (lost phone); they set it up again.
    reset_mfa: bool = False


@router.patch("/users/{grant_id}")
async def update_user(
    grant_id: uuid.UUID,
    body: UserPatch,
    admin: AdminStepUp,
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
    if body.password or body.reset_mfa:
        await _guard_credential_reset(db, redis, settings, grant, is_self, body)
    if body.password:
        grant.password_hash = _hash_or_422(body.password, grant.email)
        grant.password_changed_at = func.now()
        changes["password"] = "reset"  # noqa: S105 (audit label, not a secret)
        if grant.principal_id:
            effects["sessions"] = await revoke_all_sessions(redis, grant.principal_id)
        await clear_failures(redis, grant.email)
    if body.reset_mfa and mfa_enabled(grant):
        disable_mfa(grant)
        changes["mfa"] = "reset"
        if grant.principal_id:
            effects["sessions"] = await revoke_all_sessions(redis, grant.principal_id)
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


_RESET_COOLDOWN = 24 * 3600


async def _guard_credential_reset(
    db: DbDep,
    redis: RedisDep,
    settings: SettingsDep,
    grant: AccessGrant,
    is_self: bool,
    body: UserPatch,
) -> None:
    """Limits on resetting someone else's sign-in, so an admin cannot quietly become them:
    - never your own (use Settings), never a bootstrap admin, never a Microsoft-linked account
      (its sign-in belongs to Microsoft and carries the mailbox);
    - the password and the two-step verification of one account cannot both be reset by admins
      within 24 hours (one of them must still be the person's own).
    Every reset is audited and the person is signed out everywhere."""
    if is_self:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "change your own password and two-step settings in Settings"
        )
    if is_bootstrap_admin(settings, grant.email):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "bootstrap admins reset their own sign-in on the server (python -m app.cli)",
        )
    if grant.principal_id:
        principal = await db.get(Principal, grant.principal_id)
        linked = principal is not None and not (principal.aad_object_id or "").startswith("local:")
        if linked and body.password:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "this person signs in with Microsoft; a password can't be set for them",
            )
    if body.password and body.reset_mfa:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "reset the password or two-step verification, not both at once",
        )
    key = f"adminreset:{grant.id}"
    previous = await redis.get(key)
    kind = "password" if body.password else "mfa"
    if previous is not None:
        prev = previous.decode() if isinstance(previous, bytes) else str(previous)
        if prev != kind:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "this person's other sign-in factor was reset by an admin in the last 24 hours; "
                "they need to sign in themselves first",
            )
    await redis.set(key, kind, ex=_RESET_COOLDOWN)


@router.delete("/users/{grant_id}")
async def delete_invite(grant_id: uuid.UUID, admin: AdminStepUp, db: DbDep) -> dict[str, str]:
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


_ACCESS_ACTIONS = ("auth.", "admin.", "device.", "task.stop_all")


def _details_visible(e: AuditLog, admin: Principal) -> bool:
    """Admins see access events in full, but not the content of other people's work (tool
    inputs, drafts, approvals)."""
    return e.principal_id in (None, admin.id) or e.action.startswith(_ACCESS_ACTIONS)


@router.get("/audit")
async def audit(
    admin: AdminDep,
    db: DbDep,
    limit: int = Query(default=100, ge=1, le=500),
    scope: Literal["access", "all"] = "access",
    user: str | None = Query(default=None, max_length=320),
    action: str | None = Query(default=None, max_length=64),
    since: datetime | None = None,
    until: datetime | None = None,
    before: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    """Activity, newest first. Filters: `user` (email contains, or the target), `action`
    (prefix, e.g. "admin." or "allowance."), `since`/`until`, and `before` (an id, to page)."""
    stmt = select(AuditLog, Principal.email).outerjoin(
        Principal, Principal.id == AuditLog.principal_id
    )
    if user:
        like = f"%{user.strip().lower()}%"
        stmt = stmt.where(
            func.lower(Principal.email).like(like) | func.lower(AuditLog.target).like(like)
        )
    if action:
        stmt = stmt.where(AuditLog.action.like(f"{action.strip()}%"))
    if since:
        stmt = stmt.where(AuditLog.ts >= since)
    if until:
        stmt = stmt.where(AuditLog.ts < until)
    if before:
        stmt = stmt.where(AuditLog.id < before)
    if scope == "access":
        stmt = stmt.where(
            AuditLog.action.like("admin.%")
            | AuditLog.action.like("allowance.%")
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
                "details": e.details
                if _details_visible(e, admin)
                else {"redacted": True, "fields": sorted((e.details or {}).keys())},
            }
            for e, email in rows
        ]
    }


# --- Usage and API access (admin console) ----------------------------------------------------


@router.get("/usage")
async def usage(
    admin: AdminDep, db: DbDep, period: Literal["today", "month"] = "month"
) -> dict[str, Any]:
    """AI usage per person since the start of today or of this month (UTC): chat replies,
    tokens and estimated cost, plus the background assistant's (Mind) cost."""
    from app.api.v1.agent import _add, _empty_usage  # shared with the personal usage view

    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        start = start.replace(day=1)
    people: dict[uuid.UUID, dict[str, Any]] = {}

    def person(pid: uuid.UUID) -> dict[str, Any]:
        if pid not in people:
            people[pid] = {**_empty_usage(), "replies": 0, "background_cost_usd": 0.0}
        return people[pid]

    rows = await db.execute(
        select(Conversation.principal_id, ConversationMessage.meta)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .where(ConversationMessage.role == "assistant", ConversationMessage.created_at >= start)
    )
    for pid, meta in rows:
        meta = meta or {}
        if meta.get("kind") == "notice":
            continue
        p = person(pid)
        _add(p, meta.get("model"), meta.get("usage"))
        if meta.get("text"):
            p["replies"] += 1
    for pid, model, rep_usage in await db.execute(
        select(Report.principal_id, Report.model, Report.usage).where(Report.created_at >= start)
    ):
        _add(person(pid), model, rep_usage)
    for table in (Thought, Reflection):
        for pid, spent in await db.execute(
            select(table.principal_id, func.coalesce(func.sum(table.cost_usd), 0.0))
            .where(table.created_at >= start)
            .group_by(table.principal_id)
        ):
            person(pid)["background_cost_usd"] += float(spent or 0.0)

    names = (
        {p.id: p for p in await db.scalars(select(Principal).where(Principal.id.in_(list(people))))}
        if people
        else {}
    )
    out = []
    for pid, u in people.items():
        p = names.get(pid)
        out.append(
            {
                "principal_id": str(pid),
                "email": p.email if p else None,
                "name": p.display_name if p else None,
                "replies": u["replies"],
                "input_tokens": u["input_tokens"],
                "output_tokens": u["output_tokens"],
                "cache_read_tokens": u["cache_read_tokens"],
                "cost_usd": round(u["cost_usd"] + u["background_cost_usd"], 4),
                "background_cost_usd": round(u["background_cost_usd"], 4),
                # This month's spend on the organisation's key, against the monthly allowance.
                "allowance_spent_usd": round(await allowance.month_spend(db, pid, now), 4)
                if period == "month"
                else None,
            }
        )
    out.sort(key=lambda r: r["cost_usd"], reverse=True)
    totals = {
        k: (round(sum(r[k] for r in out), 4) if k.endswith("usd") else sum(r[k] for r in out))
        for k in ("replies", "input_tokens", "output_tokens", "cost_usd")
    }
    return {
        "period": period,
        "since": start.isoformat(),
        "people": out,
        "totals": totals,
        "allowance_usd": org_settings.value("ai_monthly_cap_usd"),
    }


@router.get("/api-tokens")
async def api_tokens(admin: AdminDep, db: DbDep) -> dict[str, Any]:
    """Every person's API tokens (never the token itself), newest first."""
    from app.api.v1.integrations import _token_view

    rows = await db.execute(
        select(ApiToken, Principal.email, Principal.display_name)
        .join(Principal, Principal.id == ApiToken.principal_id)
        .order_by(ApiToken.created_at.desc())
    )
    return {
        "tokens": [
            {
                **_token_view(t),
                "owner_email": email,
                "owner_name": name,
                "revoked_at": t.revoked_at.isoformat() if t.revoked_at else None,
            }
            for t, email, name in rows
        ]
    }


@router.delete("/api-tokens/{token_id}")
async def revoke_api_token(token_id: uuid.UUID, admin: AdminStepUp, db: DbDep) -> dict[str, Any]:
    """Revoke anyone's API token (it stops working at once)."""
    row = await db.get(ApiToken, token_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        await write_audit(
            db,
            action="admin.api_token_revoked",
            actor_type="user",
            actor_id=str(admin.id),
            principal_id=row.principal_id,
            target=str(row.id),
            details={"name": row.name},
        )
        await db.commit()
    return {"revoked": True}
