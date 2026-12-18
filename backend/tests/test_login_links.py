"""Single-use sign-in links (LINK_LOGIN_ENABLED) for servers without Microsoft sign-in yet."""

import pytest
from sqlalchemy import delete, select

from app.auth.login_links import create_login_link
from app.cli import make_login_link
from app.core.config import Settings, get_settings
from app.db.models import AccessGrant, AuditLog, Principal


@pytest.fixture(autouse=True)
async def clean_grants(db):
    await db.execute(delete(AccessGrant))
    await db.commit()
    yield
    await db.rollback()
    await db.execute(delete(AccessGrant))
    await db.commit()


@pytest.fixture
def links_on(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "link_login_enabled", True)
    monkeypatch.setattr(s, "admin_emails", ["owner@acme.example"])
    return s


async def test_disabled_by_default(client, fake_redis):
    token = await create_login_link(fake_redis, "owner@acme.example")
    assert (await client.get("/api/v1/auth/link", params={"token": token})).status_code == 404


async def test_link_signs_in_once_and_is_audited(client, fake_redis, db, links_on):
    token = await create_login_link(fake_redis, "Owner@Acme.example")
    r = await client.get("/api/v1/auth/link", params={"token": token})
    assert r.status_code == 302 and r.headers["location"].endswith("/app")
    me = (await client.get("/api/v1/auth/me")).json()
    # Sign-in links open the workspace, never administration.
    assert me["email"] == "owner@acme.example" and me["role"] == "member"

    p = await db.scalar(
        select(Principal).where(Principal.aad_object_id == "local:owner@acme.example")
    )
    assert p is not None and p.tenant_id == "local"
    event = await db.scalar(
        select(AuditLog).where(AuditLog.principal_id == p.id, AuditLog.action == "auth.sign_in")
    )
    assert event.details == {"method": "login_link"}

    client.cookies.clear()
    r = await client.get("/api/v1/auth/link", params={"token": token})
    assert "error=link_invalid" in r.headers["location"]
    # Signing in again by a new link reuses the same principal.
    r = await client.get(
        "/api/v1/auth/link",
        params={"token": await create_login_link(fake_redis, "owner@acme.example")},
    )
    assert (await client.get("/api/v1/auth/me")).json()["id"] == str(p.id)


async def test_link_respects_access_grants(client, fake_redis, db, links_on):
    db.add(AccessGrant(email="former@acme.example", role="member", status="suspended"))
    await db.commit()
    for email in ("former@acme.example", "nobody@acme.example"):
        r = await client.get(
            "/api/v1/auth/link", params={"token": await create_login_link(fake_redis, email)}
        )
        assert "error=not_allowed" in r.headers["location"]


async def test_cli_refuses_people_without_access(links_on, fake_redis, monkeypatch):
    import app.core.redis as redis_mod

    monkeypatch.setattr(redis_mod, "get_redis", lambda: fake_redis)
    url = await make_login_link("owner@acme.example")
    assert url.startswith(f"{links_on.public_base_url}/api/v1/auth/link?token=")
    with pytest.raises(SystemExit, match="no access"):
        await make_login_link("nobody@acme.example")


async def test_microsoft_login_without_entra_redirects(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "entra_client_id", "")
    r = await client.get("/api/v1/auth/login")
    assert "error=microsoft_not_configured" in r.headers["location"]


def test_production_can_start_without_entra_only_with_links():
    base = {
        "app_env": "production",
        "token_encryption_key": "k",
        "admin_emails": ["a@b.example"],
        "session_cookie_secure": True,
        "entra_tenant_id": "",
        "entra_client_id": "",
        "entra_client_secret": None,
    }
    with pytest.raises(ValueError, match="entra_tenant_id"):
        Settings(_env_file=None, **base)
    assert not Settings(_env_file=None, **base, link_login_enabled=True).entra_configured
