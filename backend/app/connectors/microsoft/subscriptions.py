"""Graph subscription lifecycle: create, renew before expiry, handle lifecycle events."""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.microsoft.graph_client import GraphClient, GraphError
from app.connectors.microsoft.webhooks import ClientStateVerifier, hash_client_state
from app.core.config import get_settings
from app.db.models import GraphSubscription

log = logging.getLogger(__name__)

# Maximum subscription lifetime per source, in minutes. Graph caps differ per resource and
# change over time — verify against the "subscription lifetime" table in the Graph docs before
# enabling a source. Keep a safety margin below the documented maximum.
SUBSCRIPTION_MAX_MINUTES: dict[str, int] = {
    "mail": 10_000,  # documented max 10,080 (just under 7 days)
    "calendar": 10_000,  # documented max 10,080
    "teams_chat": 4_200,  # verify (≈3 days)
    "teams_channel": 4_200,  # verify (≈3 days)
    "transcripts": 4_200,  # verify
    "call_records": 4_200,  # verify
}
DEFAULT_MAX_MINUTES = 60
RENEW_WHEN_REMAINING_FRACTION = 0.25
_MIN_RENEW_MARGIN = timedelta(minutes=30)


def lifetime(source: str) -> timedelta:
    return timedelta(minutes=SUBSCRIPTION_MAX_MINUTES.get(source, DEFAULT_MAX_MINUTES))


def _graph_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def needs_renewal(sub: GraphSubscription, now: datetime) -> bool:
    margin = max(lifetime(sub.source) * RENEW_WHEN_REMAINING_FRACTION, _MIN_RENEW_MARGIN)
    return sub.expires_at - now <= margin


async def create_subscription(
    db: AsyncSession,
    graph: GraphClient,
    redis: Redis,
    *,
    principal_id: object,
    source: str,
    resource: str,
    change_types: str,
) -> GraphSubscription:
    settings = get_settings()
    client_state = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + lifetime(source)
    body = {
        "changeType": change_types,
        "notificationUrl": settings.webhook_notification_url,
        "lifecycleNotificationUrl": settings.webhook_lifecycle_url,
        "resource": resource,
        "expirationDateTime": _graph_ts(expires),
        "clientState": client_state,
        "latestSupportedTlsVersion": "v1_2",
    }
    data = (await graph.request("POST", "/subscriptions", json=body)).json()
    sub = GraphSubscription(
        id=data["id"],
        principal_id=principal_id,
        source=source,
        resource=resource,
        change_types=change_types,
        client_state_hash=hash_client_state(client_state),
        expires_at=datetime.fromisoformat(data["expirationDateTime"].replace("Z", "+00:00")),
        status="active",
    )
    db.add(sub)
    await db.flush()
    await redis.set(ClientStateVerifier.cache_key(sub.id), sub.client_state_hash, ex=3600)
    log.info("graph subscription created", extra={"subscription_id": sub.id, "source": source})
    return sub


async def renew_subscription(db: AsyncSession, graph: GraphClient, sub: GraphSubscription) -> bool:
    """PATCH the expiry (this also re-authorises the subscription). Returns False if Graph no
    longer knows the subscription, in which case it is marked removed for re-creation."""
    expires = datetime.now(timezone.utc) + lifetime(sub.source)
    try:
        data = (
            await graph.request(
                "PATCH", f"/subscriptions/{sub.id}", json={"expirationDateTime": _graph_ts(expires)}
            )
        ).json()
    except GraphError as exc:
        if exc.status == 404:
            sub.status = "removed"
            log.warning("graph subscription gone", extra={"subscription_id": sub.id})
            return False
        raise
    sub.expires_at = datetime.fromisoformat(data["expirationDateTime"].replace("Z", "+00:00"))
    sub.status = "active"
    return True


async def subscriptions_due(db: AsyncSession, now: datetime) -> list[GraphSubscription]:
    horizon = (
        now + max(lifetime(s) for s in SUBSCRIPTION_MAX_MINUTES) * RENEW_WHEN_REMAINING_FRACTION
    )
    rows = await db.scalars(
        select(GraphSubscription).where(
            GraphSubscription.status == "active", GraphSubscription.expires_at <= horizon
        )
    )
    return [s for s in rows if needs_renewal(s, now)]


async def delete_subscription(db: AsyncSession, graph: GraphClient, sub: GraphSubscription) -> None:
    try:
        await graph.request("DELETE", f"/subscriptions/{sub.id}")
    except GraphError as exc:
        if exc.status != 404:
            raise
    sub.status = "deleted"
