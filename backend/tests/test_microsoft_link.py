# ruff: noqa: E501, S105
"""Connecting Microsoft 365 to an account that signs in with a password (desktop users)."""

import pytest
from sqlalchemy import delete, select

from app.auth.passwords import hash_password
from app.core.config import get_settings
from app.db.models import AccessGrant, AuditLog, OAuthTokenCache, Principal
from tests.conftest import TEST_TENANT
from tests.test_auth import FakeMsalApp, fake_msal  # noqa: F401  (autouse fixture)

PW = "Link-pass-123"
EMAIL = "exec@contoso.example"
MS_OID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture(autouse=True)
async def setup(db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "password_login_enabled", True)
    await db.execute(delete(AccessGrant))
    db.add(
        AccessGrant(email=EMAIL, role="member", status="active", password_hash=hash_password(PW))
    )
    await db.commit()
    FakeMsalApp.claims = {
        "oid": MS_OID,
        "tid": TEST_TENANT,
        "preferred_username": EMAIL.upper(),
        "name": "Exec",
    }
    yield
    await db.rollback()
    await db.execute(delete(AccessGrant))
    await db.execute(delete(Principal).where(Principal.email.in_([EMAIL, EMAIL.upper()])))
    await db.commit()


async def _password_login(client):
    r = await client.post("/api/v1/auth/password", json={"email": EMAIL, "password": PW})
    assert r.status_code == 200
    return (await client.get("/api/v1/auth/me")).json()


async def test_link_attaches_mailbox_to_the_signed_in_user(client, db, fake_redis):
    me = await _password_login(client)
    assert me["microsoft_connected"] is False
    r = await client.get("/api/v1/auth/microsoft/link")
    assert r.status_code == 302 and r.headers["location"].startswith(
        "https://login.microsoftonline.com/"
    )
    assert FakeMsalApp.last_kwargs["login_hint"] == EMAIL

    # Microsoft redirects back, possibly in another browser: no session cookie needed.
    client.cookies.clear()
    pubsub = fake_redis.pubsub()
    await pubsub.subscribe(f"events:{me['id']}")
    await pubsub.get_message(timeout=0.1)
    r = await client.get("/api/v1/auth/callback", params={"state": "state-123", "code": "c"})
    assert r.status_code == 302 and r.headers["location"].endswith("/microsoft-connected")
    assert "cos_session" not in r.headers.get("set-cookie", "")

    principals = list(
        await db.scalars(
            select(Principal)
            .where(Principal.email.ilike(EMAIL))
            .execution_options(populate_existing=True)
        )
    )
    assert (
        len(principals) == 1
        and principals[0].aad_object_id == MS_OID
        and str(principals[0].id) == me["id"]
    )
    assert await db.get(OAuthTokenCache, principals[0].id) is not None
    assert (
        await db.scalar(select(AuditLog).where(AuditLog.action == "auth.microsoft_linked"))
        is not None
    )
    msgs = []
    while (m := await pubsub.get_message(timeout=0.2)) is not None:
        if m["type"] == "message":
            msgs.append(m["data"])
    assert any("microsoft.connected" in x for x in msgs)

    # Signed in again (password), the account now reports Microsoft as connected.
    assert (await _password_login(client))["microsoft_connected"] is True


async def test_link_refuses_a_different_microsoft_account(client, db):
    await _password_login(client)
    await client.get("/api/v1/auth/microsoft/link")
    FakeMsalApp.claims = {
        **FakeMsalApp.claims,
        "preferred_username": "someone.else@contoso.example",
    }
    r = await client.get("/api/v1/auth/callback", params={"state": "state-123", "code": "c"})
    assert r.headers["location"].endswith("/microsoft-connected?error=account_mismatch")
    p = await db.scalar(
        select(Principal).where(Principal.email == EMAIL).execution_options(populate_existing=True)
    )
    assert p.aad_object_id.startswith("local:")


async def test_microsoft_sign_in_adopts_the_password_account(client, db):
    me = await _password_login(client)
    client.cookies.clear()
    await client.get("/api/v1/auth/login")
    r = await client.get("/api/v1/auth/callback", params={"state": "state-123", "code": "c"})
    assert r.status_code == 302 and r.headers["location"].endswith("/app")
    after = (await client.get("/api/v1/auth/me")).json()
    assert after["id"] == me["id"]  # same account: memory, chats and devices carry over
    count = await db.scalar(select(Principal.id).where(Principal.email.ilike(EMAIL)).limit(2))
    assert count is not None


async def test_link_url_for_the_desktop_app(client, db):
    me = await _password_login(client)
    r = await client.post(
        "/api/v1/auth/microsoft/link-url", headers={"x-csrf-token": me["csrf_token"]}
    )
    assert r.status_code == 200 and r.json()["url"].startswith("https://login.microsoftonline.com/")
    get_settings().entra_client_id, saved = "", get_settings().entra_client_id
    try:
        r = await client.post(
            "/api/v1/auth/microsoft/link-url", headers={"x-csrf-token": me["csrf_token"]}
        )
        assert r.status_code == 409
    finally:
        get_settings().entra_client_id = saved
