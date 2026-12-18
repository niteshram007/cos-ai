"""AI model settings (see app.agent.providers).

Admin (Admin page):
- GET/POST /admin/ai-endpoints, PATCH/DELETE /admin/ai-endpoints/{id}: the organisation's
  OpenAI-compatible endpoints (name, base URL, model, optional shared key, tool calling);
- POST /admin/ai-endpoints/test: try an endpoint (saved or not yet saved);
- PUT /admin/users/{grant_id}/ai: a person's AI model and key (also before they sign in).

Everyone (Settings → AI model):
- GET/PUT /me/ai: my AI model and key; POST /me/ai/test: try it.

Keys are write-only: responses carry only `key_hint` (the last four characters).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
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
)
from app.api.deps import CurrentSession, DbDep, RecentAuth, SettingsDep
from app.api.v1.admin import AdminDep, AdminStepUp
from app.audit.writer import write_audit
from app.db.models import AccessGrant, AIEndpoint, Principal

admin_router = APIRouter(prefix="/admin", tags=["admin"])
me_router = APIRouter(prefix="/me", tags=["me"])

Provider = Literal["org", "anthropic", "endpoint"]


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
    return {
        "provider": g.ai_provider or "org",
        "endpoint_id": str(g.ai_endpoint_id) if g.ai_endpoint_id else None,
        "has_key": g.ai_api_key is not None,
        "key_hint": g.ai_key_hint,
        "set_by": g.ai_set_by,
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
async def create_endpoint(body: EndpointIn, admin: AdminStepUp, db: DbDep) -> dict[str, Any]:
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
    endpoint_id: uuid.UUID, body: EndpointPatch, admin: AdminStepUp, db: DbDep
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
async def delete_endpoint(endpoint_id: uuid.UUID, admin: AdminStepUp, db: DbDep) -> dict[str, Any]:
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
    # A new key (Claude, or for the endpoint); "" removes it; absent keeps the stored one.
    api_key: str | None = Field(default=None, max_length=500)


async def _apply(db: DbDep, grant: AccessGrant, body: AIChoice, by: str) -> None:
    if body.provider == "endpoint":
        if body.endpoint_id is None or await db.get(AIEndpoint, body.endpoint_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "choose an endpoint")
        grant.ai_endpoint_id = body.endpoint_id
    else:
        grant.ai_endpoint_id = None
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
    grant_id: uuid.UUID, body: AIChoice, admin: AdminStepUp, db: DbDep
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


@me_router.put("/ai")
async def set_my_ai(
    body: AIChoice, session: CurrentSession, _recent: RecentAuth, db: DbDep
) -> dict[str, Any]:
    principal, grant = await _my_grant(db, session)
    await _apply(db, grant, body, "user")
    await write_audit(
        db,
        action="ai_model_set",
        actor_type="user",
        actor_id=str(principal.id),
        principal_id=principal.id,
        details={
            "provider": body.provider,
            "endpoint_id": str(body.endpoint_id) if body.endpoint_id else None,
            "key_changed": body.api_key is not None,
        },
    )
    await db.commit()
    return ai_view(grant)


@me_router.post("/ai/test")
async def test_my_ai(session: CurrentSession, db: DbDep, settings: SettingsDep) -> dict[str, Any]:
    principal, _ = await _my_grant(db, session)
    provider = await provider_for(db, principal, settings)
    ok, message = await check(provider, settings)
    return {"ok": ok, "message": message, "provider": provider.kind, "label": provider.label}
