"""Entra ID sign-in (authorization-code flow with PKCE, via MSAL) — backend-for-frontend.

The browser never sees Microsoft tokens: they stay in the encrypted MSAL cache in Postgres, and
the browser gets an opaque session cookie.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
import msal
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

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
from app.auth.principals import upsert_principal
from app.db.models import Principal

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
    if not settings.is_user_allowed(oid=oid, email=email):
        log.warning("sign-in rejected: user not allowed", extra={"oid": oid})
        return fail("not_allowed")

    principal = await upsert_principal(
        db, tenant_id=tid, aad_object_id=oid, email=email, display_name=claims.get("name")
    )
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

    session_id, _ = await sessions.create(principal.id)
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


@router.get("/me", response_model=MeResponse)
async def me(session: CurrentSession, db: DbDep) -> MeResponse:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    return MeResponse(
        id=str(principal.id),
        email=principal.email,
        display_name=principal.display_name,
        csrf_token=session.csrf_token,
    )
