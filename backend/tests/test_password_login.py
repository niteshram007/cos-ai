# ruff: noqa: E501, S105, S106
"""Password sign-in: admin-set passwords, lockout, change, reset, and CLI bootstrap."""

import pytest
from sqlalchemy import delete, select

from app.auth.passwords import WeakPassword, hash_password, verify_password
from app.auth.sessions import SessionStore
from app.cli import set_password
from app.core.config import get_settings
from app.db.models import AccessGrant, AuditLog

PW = "Correct-horse-9"


@pytest.fixture(autouse=True)
async def clean_grants(db):
    await db.execute(delete(AccessGrant))
    await db.commit()
    yield
    await db.rollback()
    await db.execute(delete(AccessGrant))
    await db.commit()


@pytest.fixture
def pw_on(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "password_login_enabled", True)
    monkeypatch.setattr(s, "admin_emails", ["boss@acme.example"])
    return s


async def _login(client, email, password, origin=None):
    headers = {"origin": origin} if origin else {}
    return await client.post(
        "/api/v1/auth/password", json={"email": email, "password": password}, headers=headers
    )


def test_hashing_and_policy():
    h = hash_password(PW)
    assert h.startswith("scrypt$") and PW not in h
    assert verify_password(PW, h) and not verify_password("wrong-pass-1", h)
    assert not verify_password(PW, None) and not verify_password(PW, "garbage")
    for weak in ("short", "aaaaaaaaaa", " padded-pass "):
        with pytest.raises(WeakPassword):
            hash_password(weak)


async def test_disabled_by_default(client):
    assert (await _login(client, "boss@acme.example", PW)).status_code == 404
    assert (await client.get("/api/v1/auth/methods")).json() == {
        "microsoft": True,
        "password": False,
    }


async def test_cli_bootstrap_then_sign_in(client, db, pw_on):
    assert "Password set" in await set_password("Boss@Acme.example", PW)
    with pytest.raises(SystemExit, match="no access entry"):
        await set_password("stranger@acme.example", PW)

    assert (await _login(client, "boss@acme.example", "wrong-pass-1")).status_code == 401
    r = await _login(client, " BOSS@acme.example ", PW, origin=pw_on.public_base_url)
    assert r.status_code == 200 and "cos_session" in r.headers["set-cookie"]
    me = (await client.get("/api/v1/auth/me")).json()
    assert (me["email"], me["role"], me["has_password"]) == ("boss@acme.example", "admin", True)
    assert (await client.get("/api/v1/auth/methods")).json()["password"] is True
    event = await db.scalar(
        select(AuditLog).where(AuditLog.action == "auth.sign_in").order_by(AuditLog.id.desc())
    )
    assert event.details == {"method": "password"}


async def test_cross_site_and_lockout_and_suspended(client, db, pw_on):
    await set_password("boss@acme.example", PW)
    assert (
        await _login(client, "boss@acme.example", PW, origin="https://evil.example")
    ).status_code == 403
    for _ in range(5):
        assert (await _login(client, "boss@acme.example", "wrong-pass-1")).status_code == 401
    assert (await _login(client, "boss@acme.example", PW)).status_code == 429

    db.add(
        AccessGrant(email="gone@acme.example", status="suspended", password_hash=hash_password(PW))
    )
    await db.commit()
    assert (await _login(client, "gone@acme.example", PW)).status_code == 403
    # Unknown email: same answer as a wrong password.
    assert (await _login(client, "nobody@acme.example", PW)).status_code == 401


async def test_admin_sets_and_resets_member_password(client, db, fake_redis, pw_on):
    await set_password("boss@acme.example", PW)
    await _login(client, "boss@acme.example", PW)
    csrf = (await client.get("/api/v1/auth/me")).json()["csrf_token"]
    h = {"x-csrf-token": csrf}

    assert (
        await client.post(
            "/api/v1/admin/users", json={"email": "ea@acme.example", "password": "short"}, headers=h
        )
    ).status_code == 422
    r = await client.post(
        "/api/v1/admin/users",
        json={"email": "ea@acme.example", "password": "First-pass-77"},
        headers=h,
    )
    assert (
        r.status_code == 201
        and r.json()["has_password"] is True
        and "password_hash" not in r.json()
    )
    grant_id = r.json()["id"]
    boss_cookie = client.cookies.get("cos_session")

    # The member signs in, then the admin resets their password: the member is signed out.
    client.cookies.clear()
    assert (await _login(client, "ea@acme.example", "First-pass-77")).status_code == 200
    ea_session = client.cookies.get("cos_session")
    client.cookies.clear()
    client.cookies.set("cos_session", boss_cookie)
    r = await client.patch(
        f"/api/v1/admin/users/{grant_id}", json={"password": "Second-pass-88"}, headers=h
    )
    assert r.status_code == 200 and r.json()["effects"] == {"sessions": 1}
    assert await SessionStore(fake_redis, 3600).get(ea_session) is None
    me_grant = (await client.get("/api/v1/admin/users")).json()["users"]
    boss = next(u for u in me_grant if u["email"] == "boss@acme.example")
    assert (
        await client.patch(
            f"/api/v1/admin/users/{boss['id']}", json={"password": "Other-pass-99"}, headers=h
        )
    ).status_code == 409


async def test_change_own_password_keeps_this_session_only(client, fake_redis, pw_on):
    await set_password("boss@acme.example", PW)
    await _login(client, "boss@acme.example", PW)
    other_cookie = client.cookies.get("cos_session")
    client.cookies.clear()
    await _login(client, "boss@acme.example", PW)
    csrf = (await client.get("/api/v1/auth/me")).json()["csrf_token"]
    h = {"x-csrf-token": csrf}

    bad = await client.post(
        "/api/v1/auth/password/change",
        json={"current_password": "nope-nope-1", "new_password": "New-pass-123"},
        headers=h,
    )
    assert bad.status_code == 401
    r = await client.post(
        "/api/v1/auth/password/change",
        json={"current_password": PW, "new_password": "New-pass-123"},
        headers=h,
    )
    assert r.json() == {"status": "changed"}
    assert (await client.get("/api/v1/auth/me")).status_code == 200  # this session survives
    assert await SessionStore(fake_redis, 3600).get(other_cookie) is None
    client.cookies.clear()
    assert (await _login(client, "boss@acme.example", PW)).status_code == 401
    assert (await _login(client, "boss@acme.example", "New-pass-123")).status_code == 200
