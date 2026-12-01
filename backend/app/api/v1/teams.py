"""Teams channel opt-in. Only channels the CEO explicitly opts in to are synced."""

from __future__ import annotations

import re
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.api.deps import CurrentSession, DbDep
from app.audit.writer import write_audit
from app.auth.token_store import ReauthRequired, TokenAcquisitionError
from app.connectors.microsoft.factory import sync_graph_client
from app.connectors.microsoft.graph_client import GraphError
from app.connectors.microsoft.teams import CHANNEL_SOURCE, TeamsChannelConnector
from app.db.models import GraphSubscription, Principal, SyncState

router = APIRouter(prefix="/teams", tags=["teams"])


async def _send(name: str, kwargs: dict[str, Any]) -> None:
    from app.workers.celery_app import celery_app

    await anyio.to_thread.run_sync(lambda: celery_app.send_task(name, kwargs=kwargs))


_ID = re.compile(r"[A-Za-z0-9:@._\-]{1,200}")


async def _is_member(graph: Any, user_oid: str, team_id: str, channel_id: str) -> bool:
    """The user is in the team, and for private/shared channels also in the channel."""
    in_team = False
    async for team in graph.iter_pages(f"/users/{user_oid}/joinedTeams", params={"$select": "id"}):
        if team.get("id") == team_id:
            in_team = True
            break
    if not in_team:
        return False
    channel = await graph.get_json(
        f"/teams/{team_id}/channels/{channel_id}", params={"$select": "id,membershipType"}
    )
    if (channel or {}).get("membershipType", "standard") == "standard":
        return True
    async for member in graph.iter_pages(f"/teams/{team_id}/channels/{channel_id}/members"):
        if member.get("userId") == user_oid:
            return True
    return False


@router.get("/channels")
async def list_channels(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    opted = {
        s.resource_key
        for s in await db.scalars(
            select(SyncState).where(
                SyncState.principal_id == principal.id, SyncState.source == CHANNEL_SOURCE
            )
        )
    }
    teams: list[dict[str, Any]] = []
    try:
        async with sync_graph_client(db, principal.id) as graph:
            async for team in graph.iter_pages(
                f"/users/{principal.aad_object_id}/joinedTeams",
                params={"$select": "id,displayName"},
            ):
                channels = []
                async for ch in graph.iter_pages(
                    f"/teams/{team['id']}/channels",
                    params={"$select": "id,displayName,membershipType"},
                ):
                    key = f"{team['id']}/{ch['id']}"
                    channels.append(
                        {
                            "id": ch["id"],
                            "name": ch.get("displayName"),
                            "membership": ch.get("membershipType"),
                            "opted_in": key in opted,
                        }
                    )
                teams.append(
                    {"id": team["id"], "name": team.get("displayName"), "channels": channels}
                )
        await db.commit()
    except GraphError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, {"graph_status": exc.status, "code": exc.code}
        ) from exc
    except ReauthRequired as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "reauth_required") from exc
    except TokenAcquisitionError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "app_token_failed") from exc
    return {"teams": teams}


class OptIn(BaseModel):
    team_name: str = Field(default="", max_length=256)
    channel_name: str = Field(default="", max_length=256)


@router.put("/channels/{team_id}/{channel_id}", status_code=status.HTTP_202_ACCEPTED)
async def opt_in(
    team_id: str, channel_id: str, body: OptIn, session: CurrentSession, db: DbDep
) -> dict[str, str]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None or not principal.aad_object_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "connect Microsoft 365 first")
    if not (_ID.fullmatch(team_id) and _ID.fullmatch(channel_id)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid team or channel id")
    try:
        async with sync_graph_client(db, principal.id) as graph:
            member = await _is_member(graph, principal.aad_object_id, team_id, channel_id)
        await db.commit()
    except (GraphError, TokenAcquisitionError) as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "couldn't confirm you're a member of that channel"
        ) from exc
    except ReauthRequired as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "reauth_required") from exc
    if not member:
        # Background sync reads channels with the app's own permission, which reaches every
        # channel in the tenant: only channels the person belongs to may be opted in.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "you're not a member of that channel")
    key = f"{team_id}/{channel_id}"
    existing = await db.scalar(
        select(SyncState).where(
            SyncState.principal_id == session.principal_uuid,
            SyncState.source == CHANNEL_SOURCE,
            SyncState.resource_key == key,
        )
    )
    if existing is None:
        db.add(
            SyncState(
                principal_id=session.principal_uuid,
                source=CHANNEL_SOURCE,
                resource_key=key,
                backfill_checkpoint={
                    "team_name": body.team_name,
                    "channel_name": body.channel_name,
                },
            )
        )
    await write_audit(
        db,
        action="teams.channel_opt_in",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=key,
    )
    await db.commit()
    await _send(
        "sources.channel_subscribe",
        {"principal_id": str(session.principal_uuid), "team_id": team_id, "channel_id": channel_id},
    )
    return {"status": "opted_in"}


@router.delete("/channels/{team_id}/{channel_id}")
async def opt_out(
    team_id: str, channel_id: str, session: CurrentSession, db: DbDep
) -> dict[str, str]:
    key = f"{team_id}/{channel_id}"
    resource = TeamsChannelConnector.channel_subscription(team_id, channel_id).resource
    await db.execute(
        delete(SyncState).where(
            SyncState.principal_id == session.principal_uuid,
            SyncState.source == CHANNEL_SOURCE,
            SyncState.resource_key == key,
        )
    )
    subs = list(
        await db.scalars(
            select(GraphSubscription.id).where(
                GraphSubscription.principal_id == session.principal_uuid,
                GraphSubscription.resource == resource,
                GraphSubscription.status == "active",
            )
        )
    )
    await write_audit(
        db,
        action="teams.channel_opt_out",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=key,
    )
    await db.commit()
    if subs:
        await _send("graph.unsubscribe", {"subscription_ids": subs})
    # Already-ingested messages are kept; retention policy governs their removal.
    return {"status": "opted_out"}
