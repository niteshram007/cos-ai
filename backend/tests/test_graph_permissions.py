"""Graph permissions read from tokens, colleagues' availability in chat, and the login page's
address check (2026-12-21)."""

from __future__ import annotations

import base64
import json
import uuid
from types import SimpleNamespace

from app.agent import people_tools
from app.agent.people_tools import AvailabilityIn, check_availability
from app.connectors.microsoft import permissions
from app.connectors.microsoft.graph_client import GraphError


def _jwt(payload: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


def test_scopes_and_roles_from_tokens():
    assert permissions.scopes_of(_jwt({"scp": "User.Read Presence.Read.All"})) == {
        "User.Read",
        "Presence.Read.All",
    }
    assert permissions.roles_of(_jwt({"roles": ["Presence.Read.All"]})) == {"Presence.Read.All"}
    assert permissions.scopes_of("not-a-token") == set()
    report = permissions.catalog_report({"delegated": ["Mail.Send"], "application": []})
    by = {(r["permission"], r["kind"]): r["granted"] for r in report}
    assert by[("Mail.Send", "delegated")] is True
    assert by[("Presence.Read.All", "application")] is False


class FakeGraph:
    def __init__(self, presence_status: int = 200) -> None:
        self.presence_status = presence_status
        self.posted: list[dict] = []

    async def get_json(self, path: str, **_):
        if path.endswith("ravi%40example.test"):
            return {"id": "11111111-1111-1111-1111-111111111111", "displayName": "Ravi Kumar"}
        raise GraphError(404, "NotFound", "no such user")

    async def request(self, method: str, path: str, json=None, **_):
        assert (method, path) == ("POST", "/communications/getPresencesByUserId")
        if self.presence_status != 200:
            raise GraphError(self.presence_status, "Forbidden", "Missing scope")
        self.posted.append(json)
        return SimpleNamespace(
            json=lambda: {
                "value": [
                    {"id": i, "availability": "Busy", "activity": "InACall"} for i in json["ids"]
                ]
            }
        )


async def test_availability_reads_presence_and_says_when_not_granted(monkeypatch):
    async def no_people(*a, **k):
        return []

    monkeypatch.setattr(people_tools, "find_people", no_people)
    ctx = SimpleNamespace(graph=FakeGraph(), db=None, principal=SimpleNamespace(id=uuid.uuid4()))
    out = await check_availability(
        ctx, AvailabilityIn(people=["ravi@example.test", "nobody@example.test"])
    )
    assert "Ravi Kumar: busy, in a call" in out["availability"]
    assert "Not found in the directory: nobody@example.test" in out["availability"]

    ctx.graph = FakeGraph(presence_status=403)
    out = await check_availability(ctx, AvailabilityIn(people=["ravi@example.test"]))
    assert out["availability"] == people_tools.NOT_GRANTED


async def test_methods_report_whether_the_address_may_sign_in(client):
    from app.core.config import get_settings

    public = get_settings().public_base_url.rstrip("/")
    plain = (await client.get("/api/v1/auth/methods")).json()
    assert "origin_ok" not in plain and "public_url" not in plain
    ok = (await client.get("/api/v1/auth/methods", params={"origin": public})).json()
    assert ok["origin_ok"] is True and ok["public_url"] == public
    bad = (
        await client.get("/api/v1/auth/methods", params={"origin": "https://172.16.5.123"})
    ).json()
    assert bad["origin_ok"] is False and bad["public_url"] == public
