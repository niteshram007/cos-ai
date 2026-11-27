"""Connectivity checks used for the Phase 0 exit criteria (and later, the Settings page)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status

from app.api.deps import CurrentSession, DbDep, SettingsDep
from app.audit.writer import write_audit
from app.auth.token_store import ReauthRequired, TokenAcquisitionError
from app.connectors.microsoft.factory import app_graph_client, delegated_graph_client
from app.connectors.microsoft.graph_client import GraphError
from app.db.models import Principal

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])


def _graph_failure(exc: GraphError) -> HTTPException:
    return HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        {"graph_status": exc.status, "code": exc.code, "request_id": exc.request_id},
    )


@router.get("/graph/delegated")
async def graph_delegated(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    """Calls GET /me with the principal's delegated token (refreshing it if needed)."""
    try:
        async with delegated_graph_client(db, session.principal_uuid) as graph:
            me = await graph.get_json("/me", params={"$select": "id,displayName,mail"})
    except ReauthRequired as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "reauth_required") from exc
    except GraphError as exc:
        raise _graph_failure(exc) from exc
    await write_audit(
        db,
        action="diagnostics.graph_delegated",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
    )
    await db.commit()
    return {"ok": True, "mode": "delegated", "user": me}


@router.get("/graph/app")
async def graph_app(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    """Calls GET /users/{id} with the app-only token (needs User.Read.All application)."""
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    try:
        async with app_graph_client() as graph:
            user = await graph.get_json(
                f"/users/{principal.aad_object_id}", params={"$select": "id,displayName"}
            )
    except TokenAcquisitionError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"app_token_failed: {exc}") from exc
    except GraphError as exc:
        raise _graph_failure(exc) from exc
    await write_audit(
        db,
        action="diagnostics.graph_app",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
    )
    await db.commit()
    return {"ok": True, "mode": "application", "user": user}


@router.get("/webhook")
async def webhook_config(session: CurrentSession, settings: SettingsDep) -> dict[str, str]:
    return {
        "notification_url": settings.webhook_notification_url,
        "lifecycle_url": settings.webhook_lifecycle_url,
    }
