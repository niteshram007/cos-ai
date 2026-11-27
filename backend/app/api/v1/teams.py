"""Teams channel opt-in. Only channels the CEO explicitly opts in to are synced."""

from __future__ import annotations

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
