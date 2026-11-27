import pytest

from app.connectors.microsoft.webhooks import (
    TASK_LIFECYCLE,
    TASK_PROCESS_NOTIFICATION,
    hash_client_state,
)
from app.db.models import GraphSubscription
from tests.conftest import TEST_TENANT

CLIENT_STATE = "s3cret-client-state"


@pytest.fixture
async def subscription(db, principal):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    sub = GraphSubscription(
        id=f"sub-{uuid4()}",
        principal_id=principal.id,
        source="mail",
        resource=f"users/{principal.aad_object_id}/messages",
        change_types="created,updated",
        client_state_hash=hash_client_state(CLIENT_STATE),
        expires_at=datetime.now(timezone.utc) + timedelta(days=2),
    )
    db.add(sub)
    await db.commit()
    return sub


def _notification(sub_id: str, client_state: str = CLIENT_STATE, msg_id: str = "AAMk1", **over):
    n = {
        "subscriptionId": sub_id,
        "clientState": client_state,
        "changeType": "created",
        "resource": f"Users/x/Messages/{msg_id}",
        "resourceData": {"id": msg_id},
        "tenantId": TEST_TENANT,
    }
    n.update(over)
    return n


async def test_validation_handshake_echoes_token(client):
    r = await client.post("/api/v1/webhooks/graph", params={"validationToken": "abc 123<x>"})
    assert r.status_code == 200
    assert r.text == "abc 123<x>"
    assert r.headers["content-type"].startswith("text/plain")


async def test_lifecycle_validation_handshake(client):
    r = await client.post("/api/v1/webhooks/graph/lifecycle", params={"validationToken": "tok"})
    assert (r.status_code, r.text) == (200, "tok")


async def test_valid_notification_is_enqueued_with_coalescing_delay(client, enqueue, subscription):
    r = await client.post(
        "/api/v1/webhooks/graph", json={"value": [_notification(subscription.id)]}
    )
    assert r.status_code == 202
    assert len(enqueue.calls) == 1
    task, kwargs, countdown = enqueue.calls[0]
    assert task == TASK_PROCESS_NOTIFICATION
    assert kwargs["subscription_id"] == subscription.id and kwargs["resource_id"] == "AAMk1"
    assert countdown == 10


async def test_duplicate_notifications_are_coalesced(client, enqueue, subscription):
    body = {"value": [_notification(subscription.id), _notification(subscription.id)]}
    await client.post("/api/v1/webhooks/graph", json=body)
    await client.post("/api/v1/webhooks/graph", json=body)
    assert len(enqueue.calls) == 1
    await client.post(
        "/api/v1/webhooks/graph", json={"value": [_notification(subscription.id, msg_id="other")]}
    )
    assert len(enqueue.calls) == 2


async def test_wrong_client_state_is_dropped(client, enqueue, subscription):
    r = await client.post(
        "/api/v1/webhooks/graph",
        json={"value": [_notification(subscription.id, client_state="forged")]},
    )
    assert r.status_code == 202
    assert enqueue.calls == []


async def test_unknown_subscription_and_wrong_tenant_are_dropped(client, enqueue, subscription):
    await client.post("/api/v1/webhooks/graph", json={"value": [_notification("no-such-sub")]})
    await client.post(
        "/api/v1/webhooks/graph",
        json={"value": [_notification(subscription.id, tenantId="other-tenant")]},
    )
    assert enqueue.calls == []


async def test_invalid_json_is_400(client):
    r = await client.post(
        "/api/v1/webhooks/graph", content=b"not json", headers={"content-type": "application/json"}
    )
    assert r.status_code == 400


async def test_lifecycle_event_enqueued(client, enqueue, subscription):
    body = {
        "value": [
            {
                "subscriptionId": subscription.id,
                "clientState": CLIENT_STATE,
                "lifecycleEvent": "reauthorizationRequired",
                "tenantId": TEST_TENANT,
            }
        ]
    }
    r = await client.post("/api/v1/webhooks/graph/lifecycle", json=body)
    assert r.status_code == 202
    assert enqueue.calls == [
        (
            TASK_LIFECYCLE,
            {"subscription_id": subscription.id, "event": "reauthorizationRequired"},
            0,
        )
    ]


async def test_unknown_lifecycle_event_rejected(client, enqueue, subscription):
    body = {
        "value": [
            {
                "subscriptionId": subscription.id,
                "clientState": CLIENT_STATE,
                "lifecycleEvent": "somethingElse",
                "tenantId": TEST_TENANT,
            }
        ]
    }
    await client.post("/api/v1/webhooks/graph/lifecycle", json=body)
    assert enqueue.calls == []
