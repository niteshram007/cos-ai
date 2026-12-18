"""AI model settings (see app.agent.providers).

Admin (Admin page):
- GET/POST /admin/ai-endpoints, PATCH/DELETE /admin/ai-endpoints/{id}: the organisation's
  OpenAI-compatible endpoints (name, base URL, model, optional shared key, tool calling);
- POST /admin/ai-endpoints/test: try an endpoint (saved or not yet saved);
- PUT /admin/users/{grant_id}/ai: a person's AI model and key (also before they sign in).

Everyone (Settings → AI model):
- GET /me/ai: my AI model (and any pending request); POST /me/ai/test: try the current one;
- PUT /me/ai: ask for a different one (own Claude key, own endpoint, an organisation endpoint, or
  the organisation's Claude). It waits for an admin: POST /admin/users/{id}/ai/approve | reject,
  POST /admin/users/{id}/ai/test-request. DELETE /me/ai/request withdraws it.

Keys are write-only: responses carry only `key_hint` (the last four characters).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

import anthropic
from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.agent.openai_compat import OpenAICompatClient
from app.agent.providers import (
    ChatProvider,
    check,
    clean_base_url,
    endpoint_context,
    grant_context,
    grant_of,
    hint,
    open_key,
    provider_for,
    seal_key,
    verify_claude_key,
)
from app.api.deps import CurrentSession, DbDep, SettingsDep
from app.api.v1.admin import AdminDep
from app.audit.writer import write_audit
from app.db.models import AccessGrant, AIEndpoint, Principal

admin_router = APIRouter(prefix="/admin", tags=["admin"])
me_router = APIRouter(prefix="/me", tags=["me"])

Provider = Literal["org", "anthropic", "endpoint", "custom"]


def endpoint_view(e: AIEndpoint) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "name": e.name,
        "base_url": e.base_url,
        "model": e.model,
        "tools": e.tools,
        "has_key": e.api_key is not None,
        "key_hint": e.key_hint,
    }


def ai_view(g: AccessGrant) -> dict[str, Any]:
    custom = g.ai_custom if g.ai_provider == "custom" else None
    return {
        "provider": g.ai_provider or "org",
        "endpoint_id": str(g.ai_endpoint_id) if g.ai_endpoint_id else None,
        "custom": custom,  # {"base_url", "model", "tools"} for provider "custom"
        "has_key": g.ai_api_key is not None,
        "key_hint": g.ai_key_hint,
        "set_by": g.ai_set_by,
        # What the person asked for in Settings, waiting for an admin (or None).
        "request": g.ai_request,
    }


def _url_or_422(url: str) -> str:
    try:
        return clean_base_url(url)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc


# --- admin: endpoints -------------------------------------------------------------------------


class EndpointIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=8, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    tools: bool = True


class EndpointPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    # A new key; "" removes the stored key; absent keeps it.
    api_key: str | None = Field(default=None, max_length=500)
    tools: bool | None = None


@admin_router.get("/ai-endpoints")
async def list_endpoints(admin: AdminDep, db: DbDep) -> dict[str, Any]:
    rows = await db.scalars(select(AIEndpoint).order_by(AIEndpoint.name))
    return {"endpoints": [endpoint_view(e) for e in rows]}


@admin_router.post("/ai-endpoints", status_code=status.HTTP_201_CREATED)
async def create_endpoint(body: EndpointIn, admin: AdminDep, db: DbDep) -> dict[str, Any]:
    name = body.name.strip()
    if await db.scalar(select(AIEndpoint.id).where(AIEndpoint.name == name)):
        raise HTTPException(status.HTTP_409_CONFLICT, "an endpoint with this name exists")
    endpoint = AIEndpoint(
        id=uuid.uuid4(),
        name=name,
        base_url=_url_or_422(body.base_url),
        model=body.model.strip(),
        tools=body.tools,
    )
    if body.api_key and body.api_key.strip():
        endpoint.api_key = seal_key(body.api_key.strip(), endpoint_context(endpoint.id))
        endpoint.key_hint = hint(body.api_key.strip())
    db.add(endpoint)
    await write_audit(
        db,
        action="admin.ai_endpoint_created",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=name,
        details={"base_url": endpoint.base_url, "model": endpoint.model, "key": bool(body.api_key)},
    )
    await db.commit()
    return endpoint_view(endpoint)


@admin_router.patch("/ai-endpoints/{endpoint_id}")
async def update_endpoint(
    endpoint_id: uuid.UUID, body: EndpointPatch, admin: AdminDep, db: DbDep
) -> dict[str, Any]:
    endpoint = await db.get(AIEndpoint, endpoint_id)
    if endpoint is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    changes: list[str] = []
    if body.name is not None and body.name.strip() != endpoint.name:
        if await db.scalar(select(AIEndpoint.id).where(AIEndpoint.name == body.name.strip())):
            raise HTTPException(status.HTTP_409_CONFLICT, "an endpoint with this name exists")
        endpoint.name = body.name.strip()
        changes.append("name")
    if body.base_url is not None:
        endpoint.base_url = _url_or_422(body.base_url)
        changes.append("base_url")
    if body.model is not None:
        endpoint.model = body.model.strip()
        changes.append("model")
    if body.tools is not None:
        endpoint.tools = body.tools
        changes.append("tools")
    if body.api_key is not None:
        key = body.api_key.strip()
        endpoint.api_key = seal_key(key, endpoint_context(endpoint.id)) if key else None
        endpoint.key_hint = hint(key) if key else None
        changes.append("key")
    await write_audit(
        db,
        action="admin.ai_endpoint_updated",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=endpoint.name,
        details={"changed": changes},
    )
    await db.commit()
    return endpoint_view(endpoint)


@admin_router.delete("/ai-endpoints/{endpoint_id}")
async def delete_endpoint(endpoint_id: uuid.UUID, admin: AdminDep, db: DbDep) -> dict[str, Any]:
    endpoint = await db.get(AIEndpoint, endpoint_id)
    if endpoint is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    # People who used it go back to the organisation's Claude account.
    moved: Any = await db.execute(
        update(AccessGrant)
        .where(AccessGrant.ai_endpoint_id == endpoint.id)
        .values(ai_provider="org", ai_endpoint_id=None)
    )
    await write_audit(
        db,
        action="admin.ai_endpoint_deleted",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=endpoint.name,
        details={"people_moved_to_org": moved.rowcount},
    )
    await db.delete(endpoint)
    await db.commit()
    return {"deleted": True, "people_moved_to_org": moved.rowcount}


class EndpointTest(BaseModel):
    endpoint_id: uuid.UUID | None = None
    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)


@admin_router.post("/ai-endpoints/test")
async def test_endpoint(
    body: EndpointTest, admin: AdminDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Try an endpoint: a saved one (endpoint_id), with fields overriding it, or a new one."""
    saved = await db.get(AIEndpoint, body.endpoint_id) if body.endpoint_id else None
    base_url = body.base_url or (saved.base_url if saved else None)
    model = body.model or (saved.model if saved else None)
    if not base_url or not model:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "base_url and model are required")
    key = (body.api_key or "").strip() or (
        open_key(saved.api_key, endpoint_context(saved.id)) if saved else None
    )
    client = OpenAICompatClient(_url_or_422(base_url), model.strip(), key, tools=False)
    try:
        ok, message = await check(ChatProvider("endpoint", client, model), settings)
    finally:
        await client.close()
    return {"ok": ok, "message": message}


# --- a person's choice ------------------------------------------------------------------------


class AIChoice(BaseModel):
    provider: Provider
    endpoint_id: uuid.UUID | None = None
    # provider "custom": the person's own OpenAI-compatible endpoint (anything is accepted).
    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    tools: bool = True
    # A new key (Claude, or for the endpoint); "" removes it; absent keeps the stored one.
    api_key: str | None = Field(default=None, max_length=500)


def _custom_or_422(body: AIChoice) -> dict[str, Any]:
    model = (body.model or "").strip()
    if not body.base_url or not model:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "your endpoint needs an address and a model name"
        )
    return {"base_url": _url_or_422(body.base_url), "model": model, "tools": body.tools}


async def _apply(db: DbDep, grant: AccessGrant, body: AIChoice, by: str) -> None:
    if body.provider == "endpoint":
        if body.endpoint_id is None or await db.get(AIEndpoint, body.endpoint_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "choose an endpoint")
        grant.ai_endpoint_id = body.endpoint_id
    else:
        grant.ai_endpoint_id = None
    grant.ai_custom = _custom_or_422(body) if body.provider == "custom" else None
    if body.api_key is not None:
        key = body.api_key.strip()
        grant.ai_api_key = seal_key(key, grant_context(grant.id)) if key else None
        grant.ai_key_hint = hint(key) if key else None
    elif body.provider != grant.ai_provider:
        # A key belongs to the provider it was entered for.
        grant.ai_api_key = None
        grant.ai_key_hint = None
    if body.provider == "anthropic" and grant.ai_api_key is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Claude with your own key needs an API key"
        )
    grant.ai_provider = body.provider
    grant.ai_set_by = by


@admin_router.put("/users/{grant_id}/ai")
async def set_user_ai(
    grant_id: uuid.UUID, body: AIChoice, admin: AdminDep, db: DbDep
) -> dict[str, Any]:
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    await _apply(db, grant, body, "admin")
    await write_audit(
        db,
        action="admin.ai_model_set",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=grant.email,
        details={
            "provider": body.provider,
            "endpoint_id": str(body.endpoint_id) if body.endpoint_id else None,
            "key_changed": body.api_key is not None,
        },
    )
    await db.commit()
    return ai_view(grant)


# --- me ---------------------------------------------------------------------------------------


async def _my_grant(db: DbDep, session: CurrentSession) -> tuple[Principal, AccessGrant]:
    principal = await db.get(Principal, session.principal_uuid)
    grant = await grant_of(db, principal) if principal is not None else None
    if principal is None or grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no access entry")
    return principal, grant


@me_router.get("/ai")
async def my_ai(session: CurrentSession, db: DbDep, settings: SettingsDep) -> dict[str, Any]:
    _, grant = await _my_grant(db, session)
    endpoints = await db.scalars(select(AIEndpoint).order_by(AIEndpoint.name))
    return {
        **ai_view(grant),
        "org_available": bool(settings.anthropic_api_key),
        "endpoints": [{"id": str(e.id), "name": e.name, "model": e.model} for e in endpoints],
    }


REQUEST_CONTEXT = "ai-request-key:{}"


def is_admin(principal: Principal, grant: AccessGrant, admin_session: bool = True) -> bool:
    """An admin in an admin session (password + code); in the workspace they ask like anyone."""
    return (
        admin_session
        and principal.role == "admin"
        and grant.role == "admin"
        and grant.status == "active"
    )


@me_router.put("/ai", status_code=status.HTTP_202_ACCEPTED)
async def request_my_ai(
    body: AIChoice,
    session: CurrentSession,
    db: DbDep,
    response: Response,
) -> dict[str, Any]:
    """Ask for a different AI model. Nothing changes until an admin approves it (Admin → People);
    a newer request replaces an older one. Claude keys must be real (checked with Anthropic);
    for your own endpoint any address, model and key are accepted. Admins' own changes apply
    at once (200, `applied: true`): they could set them on the People page anyway.

    No "confirm it's you" step: a person's change only takes effect once an admin approves it,
    and the key is never shown back."""
    principal, grant = await _my_grant(db, session)
    key = (body.api_key or "").strip()
    if is_admin(principal, grant, session.admin):
        if body.provider == "anthropic" and key and (problem := await verify_claude_key(key)):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, problem)
        same_target = (
            body.provider == grant.ai_provider
            and (body.endpoint_id is None or body.endpoint_id == grant.ai_endpoint_id)
            and (
                body.provider != "custom"
                or (grant.ai_custom or {}).get("base_url") == _url_or_422(body.base_url or "")
            )
        )
        # A stored key only follows the same provider and address; otherwise it is dropped,
        # so a Claude key is never sent to a local server.
        choice = body.model_copy(update={"api_key": key or (None if same_target else "")})
        await _apply(db, grant, choice, "user")
        grant.ai_request, grant.ai_request_key = None, None
        await write_audit(
            db,
            action="ai_model_changed",
            actor_type="user",
            actor_id=str(principal.id),
            principal_id=principal.id,
            details={
                "provider": body.provider,
                "endpoint_id": str(body.endpoint_id) if body.endpoint_id else None,
                "base_url": (grant.ai_custom or {}).get("base_url"),
            },
        )
        await db.commit()
        response.status_code = status.HTTP_200_OK
        return {**ai_view(grant), "applied": True}
    request: dict[str, Any] = {
        "provider": body.provider,
        "endpoint_id": None,
        "base_url": None,
        "model": None,
        "tools": None,
        "has_key": bool(key),
        "key_hint": hint(key) if key else None,
        "requested_at": datetime.now(timezone.utc).isoformat(),
    }
    if body.provider == "anthropic":
        if not key:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter your Claude API key")
        if problem := await verify_claude_key(key):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, problem)
    elif body.provider == "endpoint":
        if body.endpoint_id is None or await db.get(AIEndpoint, body.endpoint_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "choose an endpoint")
        request["endpoint_id"] = str(body.endpoint_id)
    elif body.provider == "custom":
        request.update(_custom_or_422(body))
    else:  # back to the organisation's Claude: no key
        request["has_key"], request["key_hint"], key = False, None, ""
    grant.ai_request = request
    grant.ai_request_key = seal_key(key, REQUEST_CONTEXT.format(grant.id)) if key else None
    await write_audit(
        db,
        action="ai_model_requested",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
        details={k: v for k, v in request.items() if k not in ("key_hint",)},
    )
    await db.commit()
    return {**ai_view(grant), "applied": False}


@me_router.delete("/ai/request")
async def cancel_my_request(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    principal, grant = await _my_grant(db, session)
    if grant.ai_request is not None:
        grant.ai_request, grant.ai_request_key = None, None
        await write_audit(
            db,
            action="ai_model_request_cancelled",
            actor_type="user",
            actor_id=str(principal.id),
            principal_id=principal.id,
        )
        await db.commit()
    return ai_view(grant)


def _requested(grant: AccessGrant) -> tuple[AIChoice, str | None]:
    req = grant.ai_request
    if not req:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no pending request")
    key = open_key(grant.ai_request_key, REQUEST_CONTEXT.format(grant.id))
    choice = AIChoice(
        provider=req["provider"],
        endpoint_id=uuid.UUID(req["endpoint_id"]) if req.get("endpoint_id") else None,
        base_url=req.get("base_url"),
        model=req.get("model"),
        tools=bool(req.get("tools", True)) if req.get("tools") is not None else True,
        api_key=key or "",
    )
    return choice, key


@admin_router.post("/users/{grant_id}/ai/approve")
async def approve_user_ai(grant_id: uuid.UUID, admin: AdminDep, db: DbDep) -> dict[str, Any]:
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    choice, _ = _requested(grant)
    await _apply(db, grant, choice, "user")
    request = grant.ai_request
    grant.ai_request, grant.ai_request_key = None, None
    await write_audit(
        db,
        action="admin.ai_request_approved",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=grant.email,
        details={k: v for k, v in (request or {}).items() if k != "key_hint"},
    )
    await db.commit()
    return ai_view(grant)


@admin_router.post("/users/{grant_id}/ai/reject")
async def reject_user_ai(grant_id: uuid.UUID, admin: AdminDep, db: DbDep) -> dict[str, Any]:
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    request = grant.ai_request
    if request is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no pending request")
    grant.ai_request, grant.ai_request_key = None, None
    await write_audit(
        db,
        action="admin.ai_request_rejected",
        actor_type="user",
        actor_id=str(admin.id),
        principal_id=admin.id,
        target=grant.email,
        details={"provider": request.get("provider")},
    )
    await db.commit()
    return ai_view(grant)


@admin_router.post("/users/{grant_id}/ai/test-request")
async def test_user_request(
    grant_id: uuid.UUID, admin: AdminDep, db: DbDep, settings: SettingsDep
) -> dict[str, Any]:
    """Try what a person asked for before approving it."""
    grant = await db.get(AccessGrant, grant_id)
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    choice, key = _requested(grant)
    client: Any = None
    if choice.provider == "custom":
        custom = _custom_or_422(choice)
        client = OpenAICompatClient(custom["base_url"], custom["model"], key, tools=False)
    elif choice.provider == "endpoint" and choice.endpoint_id is not None:
        endpoint = await db.get(AIEndpoint, choice.endpoint_id)
        if endpoint is None:
            return {"ok": False, "message": "That endpoint no longer exists."}
        shared = open_key(endpoint.api_key, endpoint_context(endpoint.id))
        client = OpenAICompatClient(endpoint.base_url, endpoint.model, key or shared, tools=False)
    elif choice.provider == "anthropic" and key:
        client = anthropic.AsyncAnthropic(api_key=key, max_retries=1)
    else:
        client = None
    if client is None:
        return {"ok": True, "message": "Organisation Claude: nothing to test."}
    try:
        ok, message = await check(ChatProvider(choice.provider, client, choice.provider), settings)
    finally:
        await client.close()
    return {"ok": ok, "message": message}


@me_router.post("/ai/test")
async def test_my_ai(session: CurrentSession, db: DbDep, settings: SettingsDep) -> dict[str, Any]:
    principal, _ = await _my_grant(db, session)
    provider = await provider_for(db, principal, settings)
    ok, message = await check(provider, settings)
    return {"ok": ok, "message": message, "provider": provider.kind, "label": provider.label}
