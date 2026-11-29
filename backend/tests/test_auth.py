import json
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from app.auth import msal_app
from app.db.models import AuditLog, OAuthTokenCache, Principal
from tests.conftest import CEO_EMAIL, CEO_OID, TEST_TENANT


class FakeMsalApp:
    """Stands in for msal.ConfidentialClientApplication."""

    claims: dict = {}
    error: dict | None = None

    def __init__(self, cache=None) -> None:
        self.cache = cache

    def initiate_auth_code_flow(self, scopes, redirect_uri, prompt=None, **kwargs):
        FakeMsalApp.last_kwargs = kwargs
        return {
            "state": "state-123",
            "auth_uri": "https://login.microsoftonline.com/authorize?state=state-123",
            "code_verifier": "verifier",
            "redirect_uri": redirect_uri,
            "scope": scopes,
        }

    def acquire_token_by_auth_code_flow(self, flow, auth_response):
        assert flow["code_verifier"] == "verifier"
        if FakeMsalApp.error:
            return FakeMsalApp.error
        return {"access_token": "at", "id_token_claims": FakeMsalApp.claims}


@pytest.fixture(autouse=True)
def fake_msal(monkeypatch):
    FakeMsalApp.claims = {
        "oid": CEO_OID,
        "tid": TEST_TENANT,
        "preferred_username": CEO_EMAIL,
        "name": "The CEO",
    }
    FakeMsalApp.error = None
    monkeypatch.setattr(
        msal_app, "build_msal_app", lambda settings=None, cache=None: FakeMsalApp(cache)
    )


async def _login(client, next_path: str | None = None):
    params = {"next": next_path} if next_path else {}
    r = await client.get("/api/v1/auth/login", params=params)
    assert r.status_code == 302
    assert r.headers["location"].startswith("https://login.microsoftonline.com/")
    return await client.get("/api/v1/auth/callback", params={"state": "state-123", "code": "c"})


async def test_full_sign_in_flow(client, db, fake_redis):
    r = await _login(client, next_path="/meetings")
    assert r.status_code == 302
    assert r.headers["location"] == "http://testserver/meetings"
    assert "httponly" in r.headers["set-cookie"].lower()
    # flow is single-use
    assert await fake_redis.get("oauth:flow:state-123") is None

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    body = me.json()
    assert body["email"] == CEO_EMAIL and body["csrf_token"]

    principal = await db.scalar(select(Principal).where(Principal.aad_object_id == CEO_OID))
    assert principal is not None
    assert await db.get(OAuthTokenCache, principal.id) is not None
    actions = (
        await db.scalars(select(AuditLog.action).where(AuditLog.principal_id == principal.id))
    ).all()
    assert "auth.sign_in" in actions


async def test_logout_requires_csrf(client):
    await _login(client)
    csrf = (await client.get("/api/v1/auth/me")).json()["csrf_token"]
    assert (await client.post("/api/v1/auth/logout")).status_code == 403
    assert (
        await client.post("/api/v1/auth/logout", headers={"x-csrf-token": csrf})
    ).status_code == 204
    client.cookies.clear()
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_open_redirect_blocked(client):
    r = await _login(client, next_path="//evil.example.com")
    assert r.headers["location"] == "http://testserver/app"


async def test_unknown_state_rejected(client):
    r = await client.get("/api/v1/auth/callback", params={"state": "nope", "code": "c"})
    assert r.status_code == 302
    assert parse_qs(urlsplit(r.headers["location"]).query)["error"] == ["expired_or_invalid_state"]


async def test_user_not_on_allowlist_rejected(client):
    FakeMsalApp.claims = {**FakeMsalApp.claims, "preferred_username": "intern@contoso.example"}
    r = await _login(client)
    assert "error=not_allowed" in r.headers["location"]
    assert "set-cookie" not in r.headers


async def test_other_tenant_rejected(client):
    FakeMsalApp.claims = {**FakeMsalApp.claims, "tid": "another-tenant"}
    r = await _login(client)
    assert "error=wrong_tenant" in r.headers["location"]


async def test_msal_error_rejected(client):
    FakeMsalApp.error = {"error": "invalid_grant", "error_description": "bad code"}
    r = await _login(client)
    assert "error=signin_failed" in r.headers["location"]


async def test_protected_endpoints_need_session(client):
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await client.get("/api/v1/diagnostics/graph/delegated")).status_code == 401


async def test_flow_record_expires(client, fake_redis):
    await client.get("/api/v1/auth/login")
    ttl = await fake_redis.ttl("oauth:flow:state-123")
    assert 0 < ttl <= 600
    record = json.loads(await fake_redis.get("oauth:flow:state-123"))
    assert record["next"] == "/app"
