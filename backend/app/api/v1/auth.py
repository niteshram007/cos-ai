"""Entra ID sign-in (authorization-code flow with PKCE, via MSAL) — backend-for-frontend.

The browser never sees Microsoft tokens: they stay in the encrypted MSAL cache in Postgres, and
the browser gets an opaque session cookie.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from dataclasses import replace
from typing import Any

import anyio
import msal
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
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
from app.auth.mfa import (
    clear_setup,
    create_challenge,
    disable_mfa,
    enable_mfa,
    end_challenge,
    fail_challenge,
    load_challenge,
    mfa_enabled,
    mfa_required,
    otpauth_uri,
    pending_setup,
    qr_svg,
    recovery_left,
    regenerate_recovery,
    start_setup,
    verify_mfa,
)
from app.auth.passwords import (
    WeakPassword,
    check_password,
    clear_failures,
    hash_password_async,
    locked_out,
    record_failure,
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
    # Bind the flow to this browser, so a callback URL from someone else's sign-in can't log
    # this browser into their account (login CSRF).
    binder = secrets.token_urlsafe(24)
    record = {"flow": flow, "next": _safe_next(next), "binder": _sha(binder)}
    await redis.set(f"oauth:flow:{flow['state']}", json.dumps(record), ex=_FLOW_TTL_SECONDS)
    response = RedirectResponse(flow["auth_uri"], status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        _BINDER_COOKIE,
        binder,
        max_age=_FLOW_TTL_SECONDS,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/api/v1/auth/callback",
    )
    return response


_BINDER_COOKIE = "cos_oauth_binder"


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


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
    if not record.get("link_principal"):
        # Sign-in flows must finish in the browser that started them. (Link flows may finish in
        # the system browser; they attach a mailbox to the user who started them and open no
        # session, and the account must match.)
        binder = request.cookies.get(_BINDER_COOKIE, "")
        if not binder or not hmac.compare_digest(_sha(binder), record.get("binder", "")):
            return fail("expired_or_invalid_state")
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

    # Microsoft sign-in: the second factor is Entra's (Conditional Access / security defaults).
    # It always opens the workspace, never administration: an admin uses the separate admin
    # sign-in (password + authenticator code) for that. See _password_session.
    session_id, _ = await sessions.create(principal.id, admin=False, mfa=True)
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
    if mfa_enabled(grant):
        # A link is a single factor; accounts with two-step verification use password + code.
        await db.rollback()
        return RedirectResponse(f"{base}/login?error=link_needs_mfa", status_code=302)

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
    # Sign-in links open the workspace only (administration needs the admin sign-in).
    session_id, _ = await sessions.create(principal.id, admin=False)
    return _session_redirect(settings, session_id, "/app")


# User-agent markers of the COS apps' own web views (desktop workspace.rs, android Cos.kt).
APP_USER_AGENT_TOKENS = ("ChiefOfStaffDesktop/", "ChiefOfStaffMobile/")


@router.get("/desktop")
async def desktop_sign_in(
    request: Request,
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
    code: str = "",
) -> RedirectResponse:
    """Redeem a one-time handoff from a paired app (desktop or phone): device-bound session."""
    base = settings.public_base_url.rstrip("/")
    user_agent = request.headers.get("user-agent", "")
    if not any(token in user_agent for token in APP_USER_AGENT_TOKENS):
        # Handoff links are opened only by the COS apps' own windows (desktop workspace window,
        # Android WebView); a link forwarded to someone's normal browser must not sign that
        # browser into the sender's account.
        return RedirectResponse(f"{base}/login?error=desktop_link_invalid", status_code=302)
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
        details={
            "method": "mobile_handoff" if device.kind == "mobile" else "desktop_handoff",
            "device_id": str(device.id),
            "device": device.name,
        },
    )
    await db.commit()
    # The device proved possession of its private key; it was paired with the account's
    # password (and code, when two-step verification is on).
    session_id, _ = await sessions.create(
        principal.id,
        device_id=device.id,
        # The desktop app is the workspace; administration is the browser's admin sign-in.
        admin=False,
        mfa=mfa_enabled(grant),
    )
    return _session_redirect(settings, session_id, "/app")


@router.get("/methods")
async def sign_in_methods(settings: SettingsDep, origin: str | None = None) -> dict[str, Any]:
    """Which sign-in options the login page should show. With `origin` (the page's own address)
    it also says whether sign-in is allowed from there and the app's address, so a page opened
    by another address (e.g. the server's IP) can send people to the right one (2026-12-21)."""
    out: dict[str, Any] = {
        "microsoft": settings.entra_configured,
        "password": settings.password_login_enabled,
    }
    if origin is not None:
        out["origin_ok"] = settings.origin_allowed(origin[:200])
        out["public_url"] = settings.public_base_url.rstrip("/")
    return out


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
    _same_origin(request, settings)
    await _ip_rate_limit(request, redis)
    ip = client_ip(request)
    email = normalise(body.email)
    if await locked_out(redis, email, ip):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many failed attempts; try again in 15 minutes",
        )
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == email))
    ok = await check_password(body.password, grant.password_hash if grant else None)
    if not ok or grant is None:
        await record_failure(redis, email, ip)
        log.info("password sign-in failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong email or password")
    allowed = await check_sign_in(db, settings, oid=None, email=email)
    if allowed is None:
        await db.rollback()
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this account is suspended")
    if mfa_enabled(allowed):
        await db.rollback()
        challenge = await create_challenge(redis, email)
        return Response(
            content=json.dumps({"status": "mfa_required", "challenge": challenge}),
            media_type="application/json",
        )
    await clear_failures(redis, email, ip)
    return await _password_session(db, sessions, settings, allowed, email, mfa=False)


async def _password_session(
    db: DbDep,
    sessions: SessionStoreDep,
    settings: SettingsDep,
    grant: AccessGrant,
    email: str,
    *,
    mfa: bool,
) -> Response:
    principal = await local_principal(db, grant, email)
    principal.role = grant.role
    grant.principal_id = principal.id
    await write_audit(
        db,
        action="auth.sign_in",
        actor_type="user",
        actor_id=f"password:{email}",
        principal_id=principal.id,
        details={"method": "password+totp" if mfa else "password"},
    )
    await db.commit()
    session_id, _ = await sessions.create(principal.id, admin=principal.role == "admin", mfa=mfa)
    response = Response(content=json.dumps({"status": "ok"}), media_type="application/json")
    _set_session_cookie(response, settings, session_id)
    return response


def _set_session_cookie(response: Response, settings: SettingsDep, session_id: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        session_id,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )


def client_ip(request: Request) -> str:
    """The caller's address. Behind nginx, uvicorn takes it from X-Forwarded-For, which nginx
    overwrites with the real peer and uvicorn trusts only from the proxy network."""
    return request.client.host if request.client else "unknown"


def _same_origin(request: Request, settings: SettingsDep) -> None:
    origin = request.headers.get("origin")
    if origin and not settings.origin_allowed(origin):
        # Names the app's address so the sign-in page can point people to it (2026-12-21).
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"cross-site sign-in refused; sign in at {settings.public_base_url.rstrip('/')}",
        )


_IP_ATTEMPTS_PER_MINUTE = 20


async def _ip_rate_limit(request: Request, redis: RedisDep) -> None:
    """Per-address limit on sign-in attempts (on top of the per-account lockout), so one
    address cannot spray passwords across many accounts."""
    key = f"signinrate:{client_ip(request)}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, 60)
    if count > _IP_ATTEMPTS_PER_MINUTE:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts; wait a minute")


class SecondStep(BaseModel):
    challenge: str = Field(min_length=10, max_length=100)
    code: str = Field(min_length=6, max_length=32)


@router.post("/password/verify")
async def password_second_step(
    body: SecondStep,
    request: Request,
    settings: SettingsDep,
    redis: RedisDep,
    db: DbDep,
    sessions: SessionStoreDep,
) -> Response:
    """Second sign-in step: the code from the authenticator app (or a recovery code)."""
    _same_origin(request, settings)
    await _ip_rate_limit(request, redis)
    ip = client_ip(request)
    record = await load_challenge(redis, body.challenge)
    if record is None or record.get("purpose") != "web":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign-in expired; start again")
    email = record["email"]
    if await locked_out(redis, email, ip):
        await end_challenge(redis, body.challenge)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts; try again in 15 minutes"
        )
    grant = await check_sign_in(db, settings, oid=None, email=email)
    if grant is None:
        await db.rollback()
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this account is suspended")
    used = verify_mfa(grant, body.code)
    if used is None:
        await db.rollback()
        await record_failure(redis, email, ip)
        await fail_challenge(redis, body.challenge, record)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong code")
    await end_challenge(redis, body.challenge)
    await clear_failures(redis, email, ip)
    if used == "recovery":
        await write_audit(
            db,
            action="auth.recovery_code_used",
            actor_type="user",
            actor_id=f"password:{email}",
            details={"left": recovery_left(grant)},
        )
    return await _password_session(db, sessions, settings, grant, email, mfa=True)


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
    if not await check_password(body.current_password, grant.password_hash):
        await record_failure(redis, email)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "current password is wrong")
    try:
        grant.password_hash = await hash_password_async(body.new_password, email=email)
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


# --- two-step verification and re-checks ------------------------------------------------------
async def _grant_for(db: DbDep, session: CurrentSession) -> tuple[Principal, AccessGrant]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    grant = await db.scalar(
        select(AccessGrant).where(AccessGrant.email == normalise(principal.email))
    )
    if grant is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "no access")
    return principal, grant


def _session_id(request: Request, settings: SettingsDep) -> str:
    return request.cookies.get(settings.session_cookie_name, "")


@router.get("/mfa")
async def mfa_status(session: CurrentSession, db: DbDep, settings: SettingsDep) -> dict[str, Any]:
    principal, grant = await _grant_for(db, session)
    return {
        "enabled": mfa_enabled(grant),
        "required": mfa_required(settings, principal.role),
        "recovery_codes_left": recovery_left(grant) if mfa_enabled(grant) else 0,
        "enabled_at": grant.mfa_enabled_at.isoformat() if grant.mfa_enabled_at else None,
    }


@router.post("/mfa/setup")
async def mfa_setup(session: CurrentSession, db: DbDep, redis: RedisDep) -> dict[str, str]:
    """Start (or restart) setting up an authenticator app: a new secret, as a QR code."""
    principal, grant = await _grant_for(db, session)
    if mfa_enabled(grant):
        raise HTTPException(status.HTTP_409_CONFLICT, "two-step verification is already on")
    secret = await start_setup(redis, session.principal_id)
    uri = otpauth_uri(secret, principal.email)
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": qr_svg(uri)}


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)


@router.post("/mfa/enable")
async def mfa_enable(
    body: CodeIn,
    request: Request,
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    settings: SettingsDep,
    sessions: SessionStoreDep,
) -> dict[str, Any]:
    principal, grant = await _grant_for(db, session)
    if mfa_enabled(grant):
        raise HTTPException(status.HTTP_409_CONFLICT, "two-step verification is already on")
    secret = await pending_setup(redis, session.principal_id)
    if secret is None:
        raise HTTPException(status.HTTP_410_GONE, "set-up expired; start again")
    codes = enable_mfa(grant, secret, body.code)
    if codes is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong code; check the app and try again")
    await write_audit(
        db,
        action="auth.mfa_enabled",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
    )
    await db.commit()
    await clear_setup(redis, session.principal_id)
    # Sign out every other browser session (they were opened with one factor); keep this one
    # and the paired desktop apps' sessions are re-opened by the apps with their device keys.
    current = _session_id(request, settings)
    await revoke_all_sessions(redis, principal.id)
    if current:
        await sessions.restore(current, replace(session, mfa=True, auth_at=time.time()))
    return {"status": "enabled", "recovery_codes": codes}


@router.post("/mfa/disable")
async def mfa_disable(
    body: CodeIn,
    request: Request,
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    settings: SettingsDep,
) -> dict[str, str]:
    principal, grant = await _grant_for(db, session)
    if not mfa_enabled(grant):
        return {"status": "off"}
    if mfa_required(settings, principal.role):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "two-step verification is required for this account"
        )
    await _check_code(redis, grant, principal.email, body.code)
    disable_mfa(grant)
    await write_audit(
        db,
        action="auth.mfa_disabled",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
    )
    await db.commit()
    return {"status": "off"}


@router.post("/mfa/recovery-codes")
async def mfa_new_recovery_codes(
    body: CodeIn, session: CurrentSession, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    principal, grant = await _grant_for(db, session)
    if not mfa_enabled(grant):
        raise HTTPException(status.HTTP_409_CONFLICT, "two-step verification is off")
    await _check_code(redis, grant, principal.email, body.code)
    codes = regenerate_recovery(grant)
    await write_audit(
        db,
        action="auth.mfa_recovery_regenerated",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
    )
    await db.commit()
    return {"recovery_codes": codes}


async def _check_code(redis: RedisDep, grant: AccessGrant, email: str, code: str) -> None:
    email = normalise(email)
    if await locked_out(redis, email):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts")
    if verify_mfa(grant, code) is None:
        await record_failure(redis, email)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong code")
    await clear_failures(redis, email)


class ReauthIn(BaseModel):
    password: str | None = Field(default=None, max_length=128)
    code: str | None = Field(default=None, max_length=32)


@router.post("/reauth")
async def reauth(
    body: ReauthIn,
    request: Request,
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    settings: SettingsDep,
    sessions: SessionStoreDep,
) -> dict[str, Any]:
    """Confirm it's still you before a sensitive action: the password and, when on, a code."""
    principal, grant = await _grant_for(db, session)
    email = normalise(principal.email)
    if grant.password_hash is None and not mfa_enabled(grant):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "sign out and sign in again to confirm it's you"
        )
    if await locked_out(redis, email):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts")
    if grant.password_hash is not None and not await check_password(
        body.password or "", grant.password_hash
    ):
        await record_failure(redis, email)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong password")
    if mfa_enabled(grant):
        if verify_mfa(grant, body.code or "") is None:
            await db.rollback()
            await record_failure(redis, email)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong code")
        await db.commit()
    await clear_failures(redis, email)
    sid = _session_id(request, settings)
    if sid:
        await sessions.update(sid, replace(session, auth_at=time.time()))
    return {"status": "ok", "valid_for_seconds": settings.step_up_minutes * 60}


@router.get("/reauth")
async def reauth_needs(session: CurrentSession, db: DbDep) -> dict[str, bool]:
    """What the confirm-it's-you dialog should ask for."""
    _, grant = await _grant_for(db, session)
    return {"password": grant.password_hash is not None, "code": mfa_enabled(grant)}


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
    mfa_enabled: bool = False
    # Two-step verification is mandatory for this account but not set up: show set-up first.
    mfa_setup_required: bool = False
    # Minutes without activity before the browser signs out; 0 = never (browser workspace
    # sessions since 2026-12-23, see WEB_IDLE_SIGN_OUT).
    idle_minutes: int = 30


@router.get("/me", response_model=MeResponse)
async def me(session: CurrentSession, db: DbDep, settings: SettingsDep) -> MeResponse:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    grant = await db.scalar(
        select(AccessGrant).where(AccessGrant.email == normalise(principal.email))
    )
    has_password = grant is not None and grant.password_hash is not None
    return MeResponse(
        id=str(principal.id),
        email=principal.email,
        display_name=principal.display_name,
        csrf_token=session.csrf_token,
        # "admin" only in an admin session (password + authenticator code); an admin signed in
        # with Microsoft is in the workspace like everyone else.
        role="admin" if session.admin and principal.role == "admin" else "member",
        has_password=bool(has_password),
        microsoft_connected=await microsoft_connected(db, principal.id),
        client="desktop" if session.device_id else "web",
        desktop_only=bool(
            settings.desktop_only_members and not session.device_id and not session.admin
        ),
        mfa_enabled=mfa_enabled(grant),
        mfa_setup_required=not session.mfa
        and mfa_required(settings, "admin" if session.admin else "member"),
        idle_minutes=settings.session_idle_minutes
        if session.admin or session.device_id or settings.web_idle_sign_out
        else 0,
    )
