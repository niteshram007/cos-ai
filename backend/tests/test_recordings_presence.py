"""Teams call status: the browser starts recording when Teams shows the person in a call."""

from __future__ import annotations

import uuid

from app.connectors.microsoft.graph_client import GraphError
from app.db.models import Principal
from app.recordings import presence


def _person(oid: str) -> Principal:
    return Principal(id=uuid.uuid4(), tenant_id="t", aad_object_id=oid, email="a@b.example")


async def test_in_call_activities_and_caching(fake_redis):
    calls: list[str] = []
    answers = iter(["InACall", "Available"])

    async def fetch(oid: str) -> dict:
        calls.append(oid)
        return {"availability": "Busy", "activity": next(answers)}

    p = _person(str(uuid.uuid4()))
    r = await presence.call_status(fake_redis, p, fetch)
    assert r == {"available": True, "in_call": True, "activity": "InACall"}
    # Cached: a second tab within 10 s doesn't reach Graph.
    assert (await presence.call_status(fake_redis, p, fetch))["in_call"] is True
    assert calls == [p.aad_object_id]
    await fake_redis.delete(f"presence:{p.id}")
    assert (await presence.call_status(fake_redis, p, fetch))["in_call"] is False
    # A calendar meeting is not a call; joining it (InAConferenceCall) is.
    assert "InAMeeting" not in presence.CALL_ACTIVITIES
    assert {"InAConferenceCall", "Presenting"} <= presence.CALL_ACTIVITIES


async def test_missing_permission_and_local_accounts_are_reported_not_retried(fake_redis):
    calls = 0

    async def forbidden(oid: str) -> dict:
        nonlocal calls
        calls += 1
        raise GraphError(403, "Forbidden", "Missing role Presence.Read.All")

    p = _person(str(uuid.uuid4()))
    for _ in range(3):
        r = await presence.call_status(fake_redis, p, forbidden)
        assert r == {"available": False, "reason": "permission_missing"}
    assert calls == 1 and await fake_redis.ttl(f"presence:{p.id}") > 60

    local = _person("local:boss@acme.example")
    r = await presence.call_status(fake_redis, local, forbidden)
    assert r == {"available": False, "reason": "no_microsoft_account"} and calls == 1


async def test_route(client, login, monkeypatch):
    async def in_call(redis, principal):
        return {"available": True, "in_call": True, "activity": "InACall"}

    monkeypatch.setattr(presence, "call_status", in_call)
    r = await client.get("/api/v1/recordings/live/call-status")
    assert r.status_code == 200 and r.json() == {
        "mode": "auto",
        "available": True,
        "in_call": True,
        "activity": "InACall",
    }
    # "Do nothing" when a meeting starts: Teams isn't asked at all.
    r = await client.patch(
        "/api/v1/me/preferences", json={"auto_record": "off"}, headers={"x-csrf-token": login}
    )
    assert r.status_code == 200, r.text
    r = await client.get("/api/v1/recordings/live/call-status")
    assert r.json() == {"mode": "off", "available": False, "reason": "off"}
    client.cookies.clear()
    assert (await client.get("/api/v1/recordings/live/call-status")).status_code == 401
