"""Entra ID sign-in (authorization-code flow with PKCE, via MSAL) — backend-for-frontend.

The browser never sees Microsoft tokens: they stay in the encrypted MSAL cache in Postgres, and
the browser gets an opaque session cookie.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import anyio
import msal
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from app.agent.capabilities import microsoft_connected
from app.api.deps import (
    CurrentSession,
    DbDep,
    RedisDep,
    SessionStoreDep,
    SettingsDep,
    TokenStoreDep,
)
from app.audit.writer import write_audit
from app.auth import msal_app
from app.auth.access import check_sign_in, local_principal, normalise
from app.auth.login_links import consume_login_link
from app.auth.passwords import (
    WeakPassword,
    clear_failures,
    hash_password,
    locked_out,
    record_failure,
    verify_password,
)
from app.auth.principals import adopt_local_principal, upsert_principal
from app.auth.sessions import revoke_all_sessions
from app.db.models import AccessGrant, Device, Principal
from app.devices.service import redeem_handoff
from app.realtime.bus import publish_user

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

_FLOW_TTL_SECONDS = 600


def _safe_next(next_path: str | None) -> str:
    """Only allow same-site relative paths to prevent open redirects."""
    if (
        not next_path
        or not next_path.startswith("/")
        or next_path.startswith("//")
        or "\\" in next_path
    ):
        return "/app"
    return next_path


@router.get("/login")
async def login(
    settings: SettingsDep, redis: RedisDep, next: str | None = None
) -> RedirectResponse:
    if not settings.entra_configured:
        base = settings.public_base_url.rstrip("/")
        return RedirectResponse(
            f"{base}/login?error=microsoft_not_configured", status_code=status.HTTP_302_FOUND
        )
    app = msal_app.build_msal_app(settings)
    flow: dict[str, Any] = await anyio.to_thread.run_sync(
        lambda: app.initiate_auth_code_flow(
            scopes=settings.graph_delegated_scopes,
            redirect_uri=settings.oauth_redirect_uri,
            prompt="select_account",
        )
    )
    record = {"flow": flow, "next": _safe_next(next)}
    await redis.set(f"oauth:flow:{flow['state']}", json.dumps(record), ex=_FLOW_TTL_SECONDS)
    return RedirectResponse(flow["auth_uri"], status_code=status.HTTP_302_FOUND)


async def _link_flow(
    session: CurrentSession, settings: SettingsDep, redis: RedisDep, db: DbDep
) -> str | None:
    """Start a Microsoft sign-in that, when finished, attaches the mailbox to this user.

    The sign-in may finish in another browser (the desktop app sends Microsoft pages to the
    system browser): the flow is tied to this user through server-side state, not a cookie."""
    if not settings.entra_configured:
        return None
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    app = msal_app.build_msal_app(settings)
    flow: dict[str, Any] = await anyio.to_thread.run_sync(
        lambda: app.initiate_auth_code_flow(
            scopes=settings.graph_delegated_scopes,
            redirect_uri=settings.oauth_redirect_uri,
            prompt="select_account",
            login_hint=principal.email,
        )
    )
    record = {"flow": flow, "next": "/app/settings", "link_principal": str(principal.id)}
    await redis.set(f"oauth:flow:{flow['state']}", json.dumps(record), ex=_FLOW_TTL_SECONDS)
    return str(flow["auth_uri"])


@router.get("/microsoft/link")
async def link_microsoft(
    session: CurrentSession, settings: SettingsDep, redis: RedisDep, db: DbDep
) -> RedirectResponse:
    """Connect the signed-in user's Microsoft 365 mailbox (browser: redirect to Microsoft)."""
    url = await _link_flow(session, settings, redis, db)
    base = settings.public_base_url.rstrip("/")
    return RedirectResponse(
        url or f"{base}/microsoft-connected?error=not_configured", status_code=302
    )


@router.post("/microsoft/link-url")
async def link_microsoft_url(
    session: CurrentSession, settings: SettingsDep, redis: RedisDep, db: DbDep
) -> dict[str, str]:
    """Same, as a URL the page navigates to directly, so in the desktop app the whole Microsoft
    sign-in opens in the system browser instead of inside the workspace window."""
    url = await _link_flow(session, settings, redis, db)
    if url is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Microsoft 365 isn't set up on this server yet"
        )
    return {"url": url}


@router.get("/callback")
async def callback(
    request: Request,
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
    tokens: TokenStoreDep,
) -> RedirectResponse:
    base = settings.public_base_url.rstrip("/")

    def fail(reason: str) -> RedirectResponse:
        return RedirectResponse(f"{base}/login?error={reason}", status_code=status.HTTP_302_FOUND)

    state = request.query_params.get("state")
    raw = await redis.getdel(f"oauth:flow:{state}") if state else None
    if raw is None:
        return fail("expired_or_invalid_state")
    record = json.loads(raw)

    cache = msal.SerializableTokenCache()
    app = msal_app.build_msal_app(settings, cache=cache)
    auth_response = dict(request.query_params)
    result: dict[str, Any] = await anyio.to_thread.run_sync(
        lambda: app.acquire_token_by_auth_code_flow(record["flow"], auth_response)
    )
    if "error" in result:
        log.warning(
            "sign-in failed",
            extra={
                "error": result.get("error"),
                "desc": str(result.get("error_description"))[:200],
            },
        )
        return fail("signin_failed")

    claims = result.get("id_token_claims") or {}
    oid, tid = claims.get("oid"), claims.get("tid")
    email = claims.get("preferred_username") or claims.get("email") or ""
    if not oid or tid != settings.entra_tenant_id:
        return fail("wrong_tenant")
    if record.get("link_principal"):
        return await _finish_link(
            db, redis, tokens, settings, uuid.UUID(record["link_principal"]), cache, oid, tid, email
        )
    grant = await check_sign_in(db, settings, oid=oid, email=email)
    if grant is None:
        await db.rollback()
        log.warning("sign-in rejected: no active access grant", extra={"oid": oid})
        return fail("not_allowed")

    await adopt_local_principal(db, email=email, tenant_id=tid, aad_object_id=oid)
    principal = await upsert_principal(
        db, tenant_id=tid, aad_object_id=oid, email=email, display_name=claims.get("name")
    )
    principal.role = grant.role
    grant.principal_id = principal.id
    await tokens.save(principal.id, cache, force=True)
    await write_audit(
        db,
        action="auth.sign_in",
        actor_type="user",
        actor_id=oid,
        principal_id=principal.id,
        details={"scopes": settings.graph_delegated_scopes},
    )
    await db.commit()

    session_id, _ = await sessions.create(principal.id, admin=principal.role == "admin")
    response = RedirectResponse(f"{base}{record['next']}", status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        settings.session_cookie_name,
        session_id,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",  # lax so the cookie is sent on the redirect back from Microsoft
        path="/",
    )
    return response


async def _finish_link(
    db: DbDep,
    redis: RedisDep,
    tokens: TokenStoreDep,
    settings: SettingsDep,
    principal_id: uuid.UUID,
    cache: msal.SerializableTokenCache,
    oid: str,
    tid: str,
    email: str,
) -> RedirectResponse:
    done = f"{settings.public_base_url.rstrip('/')}/microsoft-connected"
    principal = await db.get(Principal, principal_id)
    if principal is None:
        return RedirectResponse(f"{done}?error=expired", status_code=302)
    if normalise(email) != normalise(principal.email):
        log.warning("microsoft link rejected: account mismatch")
        return RedirectResponse(f"{done}?error=account_mismatch", status_code=302)
    other = await db.scalar(
        select(Principal).where(Principal.aad_object_id == oid, Principal.id != principal.id)
    )
    if other is not None:
        return RedirectResponse(f"{done}?error=already_linked", status_code=302)
    principal.tenant_id = tid
    principal.aad_object_id = oid
    await tokens.save(principal.id, cache, force=True)
    await write_audit(
        db,
        action="auth.microsoft_linked",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
        details={"scopes": settings.graph_delegated_scopes},
    )
    await db.commit()
    await publish_user(redis, principal.id, "microsoft.connected", {"email": principal.email})
    try:
        await _start_backfill(principal.id)
    except Exception:  # noqa: BLE001 - the periodic sync picks it up anyway
        log.warning("could not queue the first Microsoft sync")
    return RedirectResponse(done, status_code=302)


async def _start_backfill(principal_id: uuid.UUID) -> None:
    from app.workers.celery_app import celery_app

    await anyio.to_thread.run_sync(
        lambda: celery_app.send_task("sources.connect", kwargs={"principal_id": str(principal_id)})
    )


def _session_redirect(settings: SettingsDep, session_id: str, path: str) -> RedirectResponse:
    response = RedirectResponse(
        f"{settings.public_base_url.rstrip('/')}{path}", status_code=status.HTTP_302_FOUND
    )
    response.set_cookie(
        settings.session_cookie_name,
        session_id,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/link")
async def link_sign_in(
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
    token: str = "",
) -> RedirectResponse:
    """Redeem a single-use link from `python -m app.cli login-link` (LINK_LOGIN_ENABLED only)."""
    if not settings.link_login_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    base = settings.public_base_url.rstrip("/")
    email = await consume_login_link(redis, token)
    if email is None:
        return RedirectResponse(f"{base}/login?error=link_invalid", status_code=302)
    grant = await check_sign_in(db, settings, oid=None, email=email)
    if grant is None:
        await db.rollback()
        return RedirectResponse(f"{base}/login?error=not_allowed", status_code=302)

    principal = await local_principal(db, grant, email)
    principal.role = grant.role
    grant.principal_id = principal.id
    await write_audit(
        db,
        action="auth.sign_in",
        actor_type="user",
        actor_id=f"link:{email}",
        principal_id=principal.id,
        details={"method": "login_link"},
    )
    await db.commit()
    session_id, _ = await sessions.create(principal.id, admin=principal.role == "admin")
    return _session_redirect(settings, session_id, "/app")


@router.get("/desktop")
async def desktop_sign_in(
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
    code: str = "",
) -> RedirectResponse:
    """Redeem a one-time handoff from a paired desktop app: opens a device-bound session."""
    base = settings.public_base_url.rstrip("/")
    record = await redeem_handoff(redis, code)
    device = await db.get(Device, uuid.UUID(record["device_id"])) if record else None
    principal = await db.get(Principal, device.principal_id) if device else None
    if device is None or device.status != "active" or principal is None:
        return RedirectResponse(f"{base}/login?error=desktop_link_invalid", status_code=302)
    grant = await check_sign_in(db, settings, oid=None, email=principal.email)
    if grant is None:
        await db.rollback()
        return RedirectResponse(f"{base}/login?error=not_allowed", status_code=302)
    principal.role = grant.role
    grant.principal_id = principal.id
    await write_audit(
        db,
        action="auth.sign_in",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
        details={"method": "desktop_handoff", "device_id": str(device.id), "device": device.name},
    )
    await db.commit()
    session_id, _ = await sessions.create(
        principal.id, device_id=device.id, admin=principal.role == "admin"
    )
    return _session_redirect(settings, session_id, "/app")


@router.get("/methods")
async def sign_in_methods(settings: SettingsDep) -> dict[str, bool]:
    """Which sign-in options the login page should show."""
    return {"microsoft": settings.entra_configured, "password": settings.password_login_enabled}


class PasswordLogin(BaseModel):
    email: str
    password: str


@router.post("/password")
async def password_sign_in(
    body: PasswordLogin,
    request: Request,
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
) -> Response:
    if not settings.password_login_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != settings.public_base_url.rstrip("/"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cross-site sign-in refused")
    email = normalise(body.email)
    if await locked_out(redis, email):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many failed attempts; try again in 15 minutes",
        )
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == email))
    ok = verify_password(body.password, grant.password_hash if grant else None)
    if not ok or grant is None:
        await record_failure(redis, email)
        log.info("password sign-in failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong email or password")
    allowed = await check_sign_in(db, settings, oid=None, email=email)
    if allowed is None:
        await db.rollback()
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this account is suspended")
    await clear_failures(redis, email)
    principal = await local_principal(db, allowed, email)
    principal.role = allowed.role
    allowed.principal_id = principal.id
    await write_audit(
        db,
        action="auth.sign_in",
        actor_type="user",
        actor_id=f"password:{email}",
        principal_id=principal.id,
        details={"method": "password"},
    )
    await db.commit()
    session_id, _ = await sessions.create(principal.id, admin=principal.role == "admin")
    response = Response(content=json.dumps({"status": "ok"}), media_type="application/json")
    response.set_cookie(
        settings.session_cookie_name,
        session_id,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


@router.post("/password/change")
async def change_password(
    body: PasswordChange,
    request: Request,
    session: CurrentSession,
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
) -> dict[str, str]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    email = normalise(principal.email)
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == email))
    if grant is None or grant.password_hash is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "this account has no password")
    if await locked_out(redis, email):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts")
    if not verify_password(body.current_password, grant.password_hash):
        await record_failure(redis, email)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "current password is wrong")
    try:
        grant.password_hash = hash_password(body.new_password)
    except WeakPassword as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"password: {exc}") from exc
    grant.password_changed_at = func.now()
    await write_audit(
        db,
        action="auth.password_changed",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
    )
    await db.commit()
    await clear_failures(redis, email)
    # Sign out every other browser and app; keep this session.
    current = request.cookies.get(settings.session_cookie_name, "")
    await revoke_all_sessions(redis, principal.id)
    if current:
        await sessions.restore(current, session)
    return {"status": "changed"}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request, session: CurrentSession, sessions: SessionStoreDep, settings: SettingsDep
) -> Response:
    session_id = request.cookies.get(settings.session_cookie_name)
    if session_id:
        await sessions.delete(session_id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(settings.session_cookie_name, path="/")
    return response


class MeResponse(BaseModel):
    id: str
    email: str
    display_name: str | None
    csrf_token: str
    role: str
    has_password: bool = False
    microsoft_connected: bool = False
    # "desktop" for device-bound sessions; members on "web" may only see the download screen.
    client: str = "web"
    desktop_only: bool = False


@router.get("/me", response_model=MeResponse)
async def me(session: CurrentSession, db: DbDep, settings: SettingsDep) -> MeResponse:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    has_password = await db.scalar(
        select(AccessGrant.password_hash.is_not(None)).where(
            AccessGrant.email == normalise(principal.email)
        )
    )
    return MeResponse(
        id=str(principal.id),
        email=principal.email,
        display_name=principal.display_name,
        csrf_token=session.csrf_token,
        role=principal.role,
        has_password=bool(has_password),
        microsoft_connected=await microsoft_connected(db, principal.id),
        client="desktop" if session.device_id else "web",
        desktop_only=bool(
            settings.desktop_only_members and not session.device_id and not session.admin
        ),
    )
