"""Admin console, part two (2026-12-21): overview, monthly AI limits and top-ups, requests for
more, usage history, organisation settings, devices and sessions, recordings, health.

Same rules as app.api.v1.admin: admin role, active grant, the admin sign-in (password +
authenticator); changes also need a recent sign-in check (AdminStepUp) and are audited. Admins
see other people's access and spend, not the content of their work (no meeting titles here).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import func, select, update

from app.agent import allowance
from app.agent.spend import KINDS, month_bounds, previous_month, spend_rows, summarise
from app.api.deps import DbDep, RedisDep, SettingsDep
from app.api.v1.admin import AdminDep, AdminStepUp
from app.audit.writer import write_audit
from app.auth.mfa import mfa_enabled
from app.auth.sessions import revoke_all_sessions
from app.core import org_settings
from app.db.models import (
    AccessGrant,
    AllowanceRequest,
    AllowanceTopup,
    AuditLog,
    Device,
    Principal,
    Recording,
    SourceItem,
)
from app.intelligence.notify import notify

router = APIRouter(prefix="/admin", tags=["admin"])


def _money(value: Decimal | float | None) -> float | None:
    return None if value is None else round(float(value), 2)


async def _grant_or_404(db: DbDep, grant_id: uuid.UUID) -> AccessGrant:
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return grant


async def _audit(
    db: DbDep, admin: Principal, action: str, target: str | None, details: dict[str, Any]
) -> None:
    await write_audit(
        db,
        action=action,
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=target,
        details=details,
    )


async def _people(db: DbDep) -> dict[uuid.UUID, tuple[AccessGrant, Principal | None]]:
    rows = await db.execute(
        select(AccessGrant, Principal).outerjoin(
            Principal, Principal.id == AccessGrant.principal_id
        )
    )
    return {g.id: (g, p) for g, p in rows}


def _who(g: AccessGrant, p: Principal | None) -> dict[str, Any]:
    return {
        "grant_id": str(g.id),
        "principal_id": str(p.id) if p else None,
        "email": g.email,
        "name": p.display_name if p else None,
    }


# --- limits ----------------------------------------------------------------------------------


async def _allowances(db: DbDep, now: datetime) -> list[dict[str, Any]]:
    """Every signed-in person's limit and spend this month, from one pass over the month."""
    start, end = month_bounds(None, now)
    spent: dict[uuid.UUID, float] = {}
    for r in await spend_rows(db, start, end):
        if r.org_key and r.kind != "meetings":
            spent[r.principal_id] = spent.get(r.principal_id, 0.0) + r.cost_usd
    pending = {
        r.principal_id: r
        for r in await db.scalars(
            select(AllowanceRequest).where(
                AllowanceRequest.status == "pending",
                AllowanceRequest.month == start.date(),
            )
        )
    }
    out = []
    for g, p in (await _people(db)).values():
        if p is None:
            out.append({**_who(g, p), "source": _source(g), "cap_usd": None, "spent_usd": 0.0})
            continue
        limit = await allowance.limit_for(db, p.id, now)
        s = spent.get(p.id, 0.0)
        cap = limit["cap_usd"]
        out.append(
            {
                **_who(g, p),
                **limit,
                "spent_usd": round(s, 4),
                "percent": round(100 * s / cap, 1) if cap > 0 else None,
                "reached": cap > 0 and s >= cap,
                "request": allowance.request_view(pending[p.id]) if p.id in pending else None,
            }
        )
    return out


def _source(g: AccessGrant) -> str:
    if g.ai_monthly_cap_usd is None:
        return "default"
    return "none" if float(g.ai_monthly_cap_usd) == 0 else "custom"


@router.get("/allowances")
async def allowances(admin: AdminDep, db: DbDep) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "default_usd": float(org_settings.value("ai_monthly_cap_usd")),
        "renews_on": allowance.renews_on(now).date().isoformat(),
        "people": await _allowances(db, now),
    }


class LimitIn(BaseModel):
    mode: Literal["default", "custom", "none"]
    amount_usd: float | None = Field(default=None, gt=0, le=10_000)
    reason: str | None = Field(default=None, max_length=300)


@router.put("/users/{grant_id}/allowance")
async def set_limit(
    grant_id: uuid.UUID, body: LimitIn, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    grant = await _grant_or_404(db, grant_id)
    if body.mode == "custom" and body.amount_usd is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the monthly amount")
    old = _source(grant), _money(grant.ai_monthly_cap_usd)
    grant.ai_monthly_cap_usd = {
        "default": None,
        "none": Decimal("0"),
        "custom": Decimal(str(round(body.amount_usd or 0, 2))),
    }[body.mode]
    new = body.mode, _money(grant.ai_monthly_cap_usd)
    if old != new:
        await _audit(
            db,
            admin,
            "allowance.changed",
            grant.email,
            {"from": list(old), "to": list(new), "reason": body.reason},
        )
    await db.commit()
    if grant.principal_id:
        await allowance.forget(redis, grant.principal_id)
    return await _person_allowance(db, redis, grant)


class TopupIn(BaseModel):
    amount_usd: float = Field(gt=0, le=1_000)
    reason: str | None = Field(default=None, max_length=300)


@router.post("/users/{grant_id}/allowance/topups", status_code=status.HTTP_201_CREATED)
async def add_topup(
    grant_id: uuid.UUID, body: TopupIn, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    grant = await _grant_or_404(db, grant_id)
    if grant.principal_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "this person hasn't signed in yet")
    now = datetime.now(timezone.utc)
    if (await allowance.limit_for(db, grant.principal_id, now))["source"] == "none":
        raise HTTPException(status.HTTP_409_CONFLICT, "this person has no limit")
    db.add(
        AllowanceTopup(
            principal_id=grant.principal_id,
            month=allowance.month_start(now).date(),
            amount_usd=Decimal(str(round(body.amount_usd, 2))),
            reason=body.reason,
            granted_by=admin.id,
        )
    )
    await _audit(
        db,
        admin,
        "allowance.topup",
        grant.email,
        {"amount_usd": round(body.amount_usd, 2), "month": f"{now:%Y-%m}", "reason": body.reason},
    )
    await notify(
        db,
        grant.principal_id,
        kind="allowance",
        title=f"Your AI allowance was raised by ${body.amount_usd:g} for this month",
        body=body.reason,
        link="/app/settings",
    )
    await db.commit()
    await allowance.forget(redis, grant.principal_id)
    return await _person_allowance(db, redis, grant)


async def _person_allowance(db: DbDep, redis: Redis, grant: AccessGrant) -> dict[str, Any]:
    out: dict[str, Any] = {"grant_id": str(grant.id), "source": _source(grant)}
    if grant.principal_id is None:
        return {**out, "cap_usd": None, "topups": [], "requests": []}
    now = datetime.now(timezone.utc)
    state = await allowance.status(db, redis, grant.principal_id, now)
    topups = await db.scalars(
        select(AllowanceTopup)
        .where(
            AllowanceTopup.principal_id == grant.principal_id,
            AllowanceTopup.month == allowance.month_start(now).date(),
        )
        .order_by(AllowanceTopup.created_at)
    )
    requests = await db.scalars(
        select(AllowanceRequest)
        .where(AllowanceRequest.principal_id == grant.principal_id)
        .order_by(AllowanceRequest.created_at.desc())
        .limit(10)
    )
    return {
        **out,
        **state,
        "topups": [
            {
                "amount_usd": _money(t.amount_usd),
                "reason": t.reason,
                "created_at": t.created_at.isoformat(),
            }
            for t in topups
        ],
        "requests": [allowance.request_view(r) for r in requests],
    }


@router.get("/users/{grant_id}/allowance")
async def person_allowance(
    grant_id: uuid.UUID, admin: AdminDep, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    return await _person_allowance(db, redis, await _grant_or_404(db, grant_id))


@router.get("/allowance-requests")
async def allowance_requests(
    admin: AdminDep,
    db: DbDep,
    state: Literal["pending", "all"] = Query(default="pending", alias="status"),
) -> dict[str, Any]:
    q = select(AllowanceRequest, AccessGrant).outerjoin(
        AccessGrant, AccessGrant.principal_id == AllowanceRequest.principal_id
    )
    if state == "pending":
        q = q.where(AllowanceRequest.status == "pending")
    rows = await db.execute(q.order_by(AllowanceRequest.created_at.desc()).limit(100))
    return {
        "requests": [
            {
                **allowance.request_view(r),
                "grant_id": str(g.id) if g else None,
                "email": g.email if g else None,
            }
            for r, g in rows
        ]
    }


class DecideIn(BaseModel):
    action: Literal["topup", "raise", "decline"]
    amount_usd: float | None = Field(default=None, gt=0, le=10_000)
    note: str | None = Field(default=None, max_length=300)


@router.post("/allowance-requests/{request_id}/decide")
async def decide_request(
    request_id: uuid.UUID, body: DecideIn, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    req = await db.get(AllowanceRequest, request_id)
    if req is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if req.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"already {req.status}")
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.principal_id == req.principal_id))
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "person not found")
    now = datetime.now(timezone.utc)
    amount = round(body.amount_usd or float(req.amount_usd), 2)
    req.decided_by, req.decided_at, req.note = admin.id, now, body.note
    if body.action == "decline":
        req.status = "declined"
        title = "Your request for more AI allowance was declined"
    elif body.action == "topup":
        req.status, req.decision, req.granted_usd = "approved", "topup", Decimal(str(amount))
        db.add(
            AllowanceTopup(
                principal_id=req.principal_id,
                month=req.month,
                amount_usd=Decimal(str(amount)),
                reason=body.note or req.reason,
                granted_by=admin.id,
                request_id=req.id,
            )
        )
        title = f"You have ${amount:g} more AI allowance this month"
    else:  # raise: a new monthly limit from now on
        if (await allowance.limit_for(db, req.principal_id, now))["source"] == "none":
            raise HTTPException(status.HTTP_409_CONFLICT, "this person has no limit")
        req.status, req.decision, req.granted_usd = "approved", "raise", Decimal(str(amount))
        grant.ai_monthly_cap_usd = Decimal(str(amount))
        title = f"Your monthly AI allowance is now ${amount:g}"
    await _audit(
        db,
        admin,
        f"allowance.request_{req.status}",
        grant.email,
        {"decision": req.decision, "amount_usd": amount, "asked_usd": _money(req.amount_usd)},
    )
    await notify(
        db,
        req.principal_id,
        kind="allowance",
        title=title,
        body=body.note,
        link="/app/settings",
        dedupe_key=f"allowance-decision:{req.id}",
    )
    await db.commit()
    await allowance.forget(redis, req.principal_id)
    return allowance.request_view(req)


# --- usage history -----------------------------------------------------------------------------


def _month_or_422(month: str | None) -> str | None:
    if month is None:
        return None
    try:
        year, mon = (int(x) for x in month.split("-", 1))
        if not (2020 <= year <= 2100 and 1 <= mon <= 12):
            raise ValueError
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "month: YYYY-MM") from exc
    return f"{year:04d}-{mon:02d}"


@router.get("/usage/history")
async def usage_history(
    admin: AdminDep, db: DbDep, month: str | None = Query(default=None, max_length=7)
) -> dict[str, Any]:
    """One month's AI spend: totals, by kind, by day, by model and per person (with each
    person's limit for the current month). Months: the last 12."""
    month = _month_or_422(month)
    now = datetime.now(timezone.utc)
    start, end = month_bounds(month, now)
    rows = await spend_rows(db, start, end)
    people = await _people(db)
    by_principal = {p.id: (g, p) for g, p in people.values() if p is not None}
    per: dict[uuid.UUID, list[Any]] = {}
    for r in rows:
        per.setdefault(r.principal_id, []).append(r)
    current = start == month_bounds(None, now)[0]
    limits = {a["principal_id"]: a for a in await _allowances(db, now)} if current else {}
    out = []
    for pid, items in per.items():
        g, p = by_principal.get(pid, (None, None))
        s = summarise(items)
        out.append(
            {
                "principal_id": str(pid),
                "grant_id": str(g.id) if g else None,
                "email": (g.email if g else None) or (p.email if p else None),
                "name": p.display_name if p else None,
                "replies": sum(1 for r in items if r.reply),
                "cost_usd": s["cost_usd"],
                "org_key_cost_usd": s["org_key_cost_usd"],
                "input_tokens": s["input_tokens"],
                "output_tokens": s["output_tokens"],
                "parts": s["parts"],
                "allowance": limits.get(str(pid)),
            }
        )
    out.sort(key=lambda r: -r["cost_usd"])
    months = []
    cursor = month_bounds(None, now)[0]
    for _ in range(12):
        months.append(f"{cursor:%Y-%m}")
        cursor = previous_month(cursor)
    return {
        "month": f"{start:%Y-%m}",
        "current": current,
        "months": months,
        "kinds": list(KINDS),
        "totals": summarise(rows),
        "people": out,
    }


# --- overview ----------------------------------------------------------------------------------


async def _queue_length(settings: SettingsDep, queue: str) -> int | None:
    try:
        broker = Redis.from_url(settings.celery_broker_url)
        try:
            return int(await broker.llen(queue))
        finally:
            await broker.aclose()
    except Exception:  # noqa: BLE001 - shown as unknown
        return None


async def _graph_presence(db: DbDep, redis: Redis) -> str:
    """Teams call detection: "ok", "permission_missing", "unavailable" or
    "no_microsoft_account"."""
    from app.recordings.presence import call_status

    principal = await db.scalar(
        select(Principal)
        .join(AccessGrant, AccessGrant.principal_id == Principal.id)
        .where(AccessGrant.status == "active", ~Principal.aad_object_id.like("local:%"))
        .limit(1)
    )
    if principal is None:
        return "no_microsoft_account"
    result = await call_status(redis, principal, db=db)
    return "ok" if result.get("available") else str(result.get("reason") or "unavailable")


@router.get("/overview")
async def overview(
    admin: AdminDep, db: DbDep, redis: RedisDep, settings: SettingsDep
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    start, end = month_bounds(None, now)
    last_start = previous_month(start)
    this = summarise(await spend_rows(db, start, end))
    last_rows = await spend_rows(db, last_start, start)
    last = summarise(last_rows)
    same_point = last_start + (now - start)
    last_to_date = round(
        sum(
            r.cost_usd
            for r in last_rows
            if datetime(r.day.year, r.day.month, r.day.day, tzinfo=timezone.utc) < same_point
        ),
        4,
    )
    budget = float(org_settings.value("ai_org_budget_usd"))

    people = await _people(db)
    counts = {"active": 0, "invited": 0, "suspended": 0}
    week_ago = now - timedelta(days=7)
    signed_in_7d = mfa_off = 0
    for g, _p in people.values():
        counts[g.status] = counts.get(g.status, 0) + 1
        if g.last_login_at and g.last_login_at >= week_ago:
            signed_in_7d += 1
        if g.status == "active" and g.role == "admin" and not mfa_enabled(g):
            mfa_off += 1

    limits = await _allowances(db, now)
    near = sorted(
        (a for a in limits if a.get("percent") is not None and a["percent"] >= 80),
        key=lambda a: -(a["percent"] or 0),
    )
    by_person: dict[str, float] = {}
    for r in await spend_rows(db, start, end):
        by_person[str(r.principal_id)] = by_person.get(str(r.principal_id), 0.0) + r.cost_usd
    names = {str(p.id): (g, p) for g, p in people.values() if p is not None}
    top = [
        {**_who(*names[pid]), "cost_usd": round(c, 4)}
        for pid, c in sorted(by_person.items(), key=lambda x: -x[1])[:5]
        if pid in names
    ]

    pending_requests = [a for a in limits if a.get("request")]
    model_requests = int(
        await db.scalar(
            select(func.count()).select_from(AccessGrant).where(AccessGrant.ai_request.is_not(None))
        )
        or 0
    )

    week = now - timedelta(days=7)
    failed = int(
        await db.scalar(
            select(func.count())
            .select_from(Recording)
            .where(Recording.status == "failed", Recording.updated_at >= week)
        )
        or 0
    )
    working = int(
        await db.scalar(
            select(func.count())
            .select_from(Recording)
            .where(Recording.status.in_(("uploaded", "transcribing")))
        )
        or 0
    )
    refining = int(
        await db.scalar(
            select(func.count())
            .select_from(SourceItem)
            .where(
                SourceItem.extra["stt_refine"].astext == "pending", SourceItem.is_deleted.is_(False)
            )
        )
        or 0
    )
    recent = await db.execute(
        select(AuditLog, Principal.email)
        .outerjoin(Principal, Principal.id == AuditLog.principal_id)
        .where(AuditLog.action.like("admin.%") | AuditLog.action.like("allowance.%"))
        .order_by(AuditLog.id.desc())
        .limit(8)
    )
    return {
        "people": {**counts, "signed_in_7d": signed_in_7d, "admins_without_2step": mfa_off},
        "spend": {
            "month": f"{start:%Y-%m}",
            "this_month": this,
            "last_month_usd": last["cost_usd"],
            "last_month_to_date_usd": last_to_date,
            "last_month_daily": last["daily"],
            "budget_usd": budget,
            "budget_percent": round(100 * this["org_key_cost_usd"] / budget, 1)
            if budget > 0
            else None,
        },
        "limits": {
            "default_usd": float(org_settings.value("ai_monthly_cap_usd")),
            "near": near[:10],
            "reached": sum(1 for a in limits if a.get("reached")),
        },
        "top_spenders": top,
        "pending": {
            "allowance_requests": [
                {**_who(*people[uuid.UUID(a["grant_id"])]), **a["request"]}
                for a in pending_requests
            ],
            "model_requests": model_requests,
        },
        "health": {
            "transcribe_queue": await _queue_length(settings, "transcribe"),
            "recordings_working": working,
            "recordings_failed_7d": failed,
            "accurate_passes_waiting": refining,
            "anthropic_configured": bool(settings.anthropic_api_key),
            "teams_call_detection": await _graph_presence(db, redis),
        },
        "recent_activity": [
            {
                "id": e.id,
                "ts": e.ts.isoformat(),
                "action": e.action,
                "user": email,
                "target": e.target,
            }
            for e, email in recent
        ],
    }


@router.get("/graph-permissions")
async def graph_permissions(
    admin: AdminDep, redis: RedisDep, refresh: bool = False
) -> dict[str, Any]:
    """Which Microsoft Graph permissions are granted now (read from the tokens) and what each
    one enables. Grants in Entra show up here within 15 minutes, or at once with refresh."""
    from app.connectors.microsoft import permissions

    if refresh:
        await redis.delete(permissions.CACHE_KEY)
    grants = await permissions.granted(redis)
    return {**grants, "catalog": permissions.catalog_report(grants)}


@router.post("/health/anthropic")
async def check_anthropic(admin: AdminDep, settings: SettingsDep) -> dict[str, Any]:
    """A free call (list models) with the organisation's key."""
    import anthropic

    from app.api.v1.chat import _anthropic_client

    if not settings.anthropic_api_key:
        return {"ok": False, "message": "No organisation key is set on the server."}
    client = _anthropic_client(settings.anthropic_api_key, settings.anthropic_workspace_id)
    try:
        await client.models.list(limit=1)
    except anthropic.AuthenticationError:
        return {"ok": False, "message": "Anthropic refused the key."}
    except anthropic.APIStatusError as exc:
        return {"ok": False, "message": f"Anthropic answered {exc.status_code}."}
    except anthropic.APIConnectionError:
        return {"ok": False, "message": "Couldn't reach Anthropic from the server."}
    return {"ok": True, "message": "The organisation's Claude key works."}


# --- settings ----------------------------------------------------------------------------------


@router.get("/settings")
async def get_org_settings(admin: AdminDep, db: DbDep) -> dict[str, Any]:
    return {"settings": await org_settings.describe(db)}


class SettingsIn(BaseModel):
    # key -> new value, or null to go back to the server's value
    changes: dict[str, Any] = Field(min_length=1, max_length=20)


@router.put("/settings")
async def put_org_settings(
    body: SettingsIn, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    try:
        done = await org_settings.apply(db, body.changes, admin.id)
    except org_settings.InvalidSetting as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if done:
        await _audit(db, admin, "admin.settings_changed", None, {"changes": done})
    await db.commit()
    await org_settings.refresh(db, force=True)
    if "ai_monthly_cap_usd" in done:  # limits shown everywhere change at once
        async for key in redis.scan_iter(match="allowance:*"):
            await redis.delete(key)
    return {"settings": await org_settings.describe(db), "changed": sorted(done)}


# --- devices and sessions ----------------------------------------------------------------------


async def _live_sessions(redis: Redis, principal_id: uuid.UUID) -> int:
    keys = list(await redis.smembers(f"sessions:{principal_id}"))
    return int(await redis.exists(*keys)) if keys else 0


def _device_view(d: Device) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "name": d.name,
        "platform": d.platform,
        "kind": d.kind,
        "app_version": d.app_version,
        "status": d.status,
        "last_seen_at": d.last_seen_at.isoformat() if d.last_seen_at else None,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "revoked_at": d.revoked_at.isoformat() if d.revoked_at else None,
    }


@router.get("/users/{grant_id}/devices")
async def person_devices(
    grant_id: uuid.UUID, admin: AdminDep, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    grant = await _grant_or_404(db, grant_id)
    if grant.principal_id is None:
        return {"devices": [], "sessions": 0}
    devices = await db.scalars(
        select(Device)
        .where(Device.principal_id == grant.principal_id)
        .order_by(Device.created_at.desc())
    )
    return {
        "devices": [_device_view(d) for d in devices],
        "sessions": await _live_sessions(redis, grant.principal_id),
    }


@router.post("/devices/{device_id}/revoke")
async def revoke_person_device(
    device_id: uuid.UUID, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    from app.devices.service import revoke_device

    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if device.status != "revoked":
        await revoke_device(db, redis, device, actor_id=str(admin.id))
        owner = await db.get(Principal, device.principal_id)
        await _audit(
            db,
            admin,
            "admin.device_revoked",
            owner.email if owner else None,
            {"device": device.name, "platform": device.platform},
        )
        await db.commit()
    return _device_view(device)


@router.post("/users/{grant_id}/sign-out")
async def sign_out_everywhere(
    grant_id: uuid.UUID, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, int]:
    grant = await _grant_or_404(db, grant_id)
    if grant.principal_id is None:
        return {"sessions": 0}
    if grant.principal_id == admin.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "use Sign out in your own menu")
    removed = await revoke_all_sessions(redis, grant.principal_id)
    await _audit(db, admin, "admin.signed_out", grant.email, {"sessions": removed})
    await db.commit()
    return {"sessions": removed}


@router.get("/security")
async def security(admin: AdminDep, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    """Per person: sign-in sessions open now, active devices, two-step verification."""
    device_counts: dict[uuid.UUID, int] = {
        pid: int(n)
        for pid, n in await db.execute(
            select(Device.principal_id, func.count())
            .where(Device.status == "active")
            .group_by(Device.principal_id)
        )
    }
    out = []
    for g, p in (await _people(db)).values():
        out.append(
            {
                **_who(g, p),
                "role": g.role,
                "status": g.status,
                "mfa_enabled": mfa_enabled(g),
                "has_password": g.password_hash is not None,
                "microsoft": p is not None and not (p.aad_object_id or "").startswith("local:"),
                "last_login_at": g.last_login_at.isoformat() if g.last_login_at else None,
                "sessions": await _live_sessions(redis, p.id) if p else 0,
                "devices": int(device_counts.get(p.id, 0)) if p else 0,
            }
        )
    out.sort(key=lambda r: (r["status"] != "active", r["email"]))
    return {"people": out}


# --- recordings --------------------------------------------------------------------------------


@router.get("/recordings")
async def recordings(
    admin: AdminDep,
    db: DbDep,
    state: Literal["attention", "recent"] = Query(default="attention"),
) -> dict[str, Any]:
    """Recordings being transcribed or failed (attention), or the last 50 (recent). Owners and
    states only: titles are not shown."""
    q = select(Recording, Principal.email).join(Principal, Principal.id == Recording.principal_id)
    if state == "attention":
        q = q.where(
            Recording.status.in_(("uploaded", "transcribing", "failed"))
            | (
                (Recording.status == "recording")
                & (Recording.updated_at < datetime.now(timezone.utc) - timedelta(hours=1))
            )
        )
    rows = list(await db.execute(q.order_by(Recording.created_at.desc()).limit(50)))
    refine: dict[uuid.UUID, str | None] = {}
    ids = [r.transcript_item_id for r, _ in rows if r.transcript_item_id]
    if ids:
        refine = {
            item_id: state
            for item_id, state in await db.execute(
                select(SourceItem.id, SourceItem.extra["stt_refine"].astext).where(
                    SourceItem.id.in_(ids)
                )
            )
        }
    from app.recordings.service import duration_seconds

    out = []
    for r, email in rows:
        d = duration_seconds(r)
        out.append(
            {
                "id": str(r.id),
                "owner": email,
                "origin": r.origin,
                "status": r.status,
                "error": (r.error or "")[:300] or None,
                "created_at": r.created_at.isoformat(),
                "updated_at": r.updated_at.isoformat(),
                "duration_seconds": round(d) if d is not None else None,
                "has_audio": r.audio_deleted_at is None and bool(r.chunks),
                "accurate_pass": refine.get(r.transcript_item_id) if r.transcript_item_id else None,
                "can_retry": r.status == "failed" and r.audio_deleted_at is None and bool(r.chunks),
            }
        )
    if state == "attention":
        waiting = await db.execute(
            select(Recording, Principal.email)
            .join(Principal, Principal.id == Recording.principal_id)
            .join(SourceItem, SourceItem.id == Recording.transcript_item_id)
            .where(SourceItem.extra["stt_refine"].astext == "pending")
        )
        seen = {o["id"] for o in out}
        for r, email in waiting:
            if str(r.id) not in seen:
                d = duration_seconds(r)
                out.append(
                    {
                        "id": str(r.id),
                        "owner": email,
                        "origin": r.origin,
                        "status": r.status,
                        "error": None,
                        "created_at": r.created_at.isoformat(),
                        "updated_at": r.updated_at.isoformat(),
                        "duration_seconds": round(d) if d is not None else None,
                        "has_audio": r.audio_deleted_at is None and bool(r.chunks),
                        "accurate_pass": "pending",
                        "can_retry": False,
                    }
                )
    return {"recordings": out}


@router.post("/recordings/{recording_id}/retry")
async def retry_recording(
    recording_id: uuid.UUID, admin: AdminStepUp, db: DbDep, redis: RedisDep
) -> dict[str, str]:
    rec = await db.get(Recording, recording_id)
    if rec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if rec.status != "failed" or rec.audio_deleted_at is not None or not rec.chunks:
        raise HTTPException(status.HTTP_409_CONFLICT, "only a failed recording with its audio")
    await db.execute(
        update(Recording)
        .where(Recording.id == rec.id, Recording.status == "failed")
        .values(status="uploaded", error=None, updated_at=func.now())
    )
    owner = await db.get(Principal, rec.principal_id)
    await _audit(
        db,
        admin,
        "admin.recording_retried",
        owner.email if owner else None,
        {"recording": str(rec.id)},
    )
    await db.commit()
    await redis.delete(f"rec-deliveries:{rec.id}")
    from app.workers.celery_app import celery_app

    celery_app.send_task("recordings.transcribe", kwargs={"recording_id": str(rec.id)})
    return {"status": "queued"}
