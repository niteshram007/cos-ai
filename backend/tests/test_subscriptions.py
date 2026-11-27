import json
from datetime import datetime, timedelta, timezone

import httpx
import respx

from app.connectors.microsoft.graph_client import GraphClient
from app.connectors.microsoft.subscriptions import (
    create_subscription,
    needs_renewal,
    renew_subscription,
)
from app.connectors.microsoft.webhooks import ClientStateVerifier, hash_client_state
from app.db.models import GraphSubscription

BASE = "https://graph.microsoft.com/v1.0"


async def _token() -> str:
    return "t"


def _graph() -> GraphClient:
    async def no_sleep(_: float) -> None:
        return None

    return GraphClient(_token, base_url=BASE, sleep=no_sleep)


def test_needs_renewal_thresholds():
    now = datetime.now(timezone.utc)
    sub = GraphSubscription(source="mail", expires_at=now + timedelta(days=5))
    assert not needs_renewal(sub, now)
    sub.expires_at = now + timedelta(days=1)  # < 25% of ~7 days
    assert needs_renewal(sub, now)
    sub = GraphSubscription(source="unknown", expires_at=now + timedelta(minutes=20))
    assert needs_renewal(sub, now)  # min 30-minute margin applies


@respx.mock
async def test_create_subscription_stores_hashed_client_state(db, principal, fake_redis):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.update(body)
        return httpx.Response(
            201, json={"id": "sub-created-1", "expirationDateTime": body["expirationDateTime"]}
        )

    respx.post(f"{BASE}/subscriptions").mock(side_effect=handler)
    async with _graph() as graph:
        sub = await create_subscription(
            db,
            graph,
            fake_redis,
            principal_id=principal.id,
            source="mail",
            resource=f"users/{principal.aad_object_id}/messages",
            change_types="created,updated",
        )
    await db.commit()

    assert captured["notificationUrl"] == "http://testserver/api/v1/webhooks/graph"
    assert (
        captured["lifecycleNotificationUrl"] == "http://testserver/api/v1/webhooks/graph/lifecycle"
    )
    assert sub.client_state_hash == hash_client_state(captured["clientState"])
    assert captured["clientState"] not in sub.client_state_hash
    assert (
        await fake_redis.get(ClientStateVerifier.cache_key("sub-created-1"))
        == sub.client_state_hash
    )


@respx.mock
async def test_renew_marks_removed_on_404(db, principal):
    sub = GraphSubscription(
        id="sub-gone",
        principal_id=principal.id,
        source="mail",
        resource="r",
        change_types="created",
        client_state_hash="h",
        expires_at=datetime.now(timezone.utc),
    )
    db.add(sub)
    await db.flush()
    respx.patch(f"{BASE}/subscriptions/sub-gone").mock(
        return_value=httpx.Response(404, json={"error": {"code": "ResourceNotFound"}})
    )
    async with _graph() as graph:
        assert await renew_subscription(db, graph, sub) is False
    assert sub.status == "removed"
    await db.rollback()


@respx.mock
async def test_renew_updates_expiry(db, principal):
    sub = GraphSubscription(
        id="sub-renew",
        principal_id=principal.id,
        source="calendar",
        resource="r",
        change_types="created",
        client_state_hash="h",
        expires_at=datetime.now(timezone.utc),
    )
    db.add(sub)
    await db.flush()
    new_expiry = "2030-01-01T00:00:00Z"
    respx.patch(f"{BASE}/subscriptions/sub-renew").mock(
        return_value=httpx.Response(200, json={"id": "sub-renew", "expirationDateTime": new_expiry})
    )
    async with _graph() as graph:
        assert await renew_subscription(db, graph, sub) is True
    assert sub.expires_at.year == 2030
    await db.rollback()
