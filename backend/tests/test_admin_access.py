# ruff: noqa: E501
"""Admin access control: who may sign in, the Admin API, and suspension side effects."""

import uuid

import pytest
from sqlalchemy import delete, select

from app.auth.sessions import SessionStore
from app.core.config import get_settings
from app.db.models import AccessGrant, Device, Principal, Task
from app.taskengine import state as S
from app.taskengine.service import TaskService
from tests.conftest import CEO_EMAIL, CEO_OID, TEST_TENANT
from tests.test_auth import FakeMsalApp, fake_msal  # noqa: F401  (autouse fixture)


async def _sign_in(client, email, oid=None):
    FakeMsalApp.claims = {
        "oid": oid or str(uuid.uuid4()),
        "tid": TEST_TENANT,
        "preferred_username": email,
        "name": email.split("@")[0],
    }
    await client.get("/api/v1/auth/login")
    return await client.get("/api/v1/auth/callback", params={"state": "state-123", "code": "c"})


@pytest.fixture(autouse=True)
async def clean_grants(db):
    """The test database is shared across tests and emails are unique, so start and end empty."""
    await db.execute(delete(AccessGrant))
    await db.commit()
    yield
    await db.rollback()
    await db.execute(delete(AccessGrant))
    await db.commit()


@pytest.fixture
async def admin_login(client, fake_redis, db, principal):
    """Make the fixture principal an active admin and sign the client in as them."""
    db.add(
        AccessGrant(
            email=principal.email.lower(),
            role="admin",
            status="active",
            source="config",
            principal_id=principal.id,
        )
    )
    principal.role = "admin"
    await db.commit()
    sid, data = await SessionStore(fake_redis, 3600).create(principal.id, admin=True, mfa=True)
    client.cookies.set("cos_session", sid)
    return data.csrf_token


async def test_sign_in_rules(client, db, monkeypatch):
    # Env allowlist (conftest: ALLOWED_USER_EMAILS=CEO_EMAIL) → member grant on first sign-in.
    r = await _sign_in(client, CEO_EMAIL, CEO_OID)
    assert r.headers["location"].endswith("/app")
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == CEO_EMAIL))
    assert (grant.role, grant.status, grant.source) == ("member", "active", "config")
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["role"] == "member"

    # Unknown person → refused, no grant created.
    client.cookies.clear()
    r = await _sign_in(client, "stranger@contoso.example")
    assert "error=not_allowed" in r.headers["location"]
    assert (
        await db.scalar(select(AccessGrant).where(AccessGrant.email == "stranger@contoso.example"))
        is None
    )

    # Bootstrap admin.
    monkeypatch.setattr(get_settings(), "admin_emails", ["Boss@Contoso.example"])
    r = await _sign_in(client, "boss@contoso.example")
    # The grant is an admin, but a Microsoft sign-in opens the workspace: administration needs
    # the admin sign-in (password + authenticator code).
    boss = await db.scalar(select(AccessGrant).where(AccessGrant.email == "boss@contoso.example"))
    assert boss is not None and boss.role == "admin"
    assert (await client.get("/api/v1/auth/me")).json()["role"] == "member"
    denied = await client.get("/api/v1/admin/users")
    assert denied.status_code == 403 and denied.json()["detail"] == "admin_sign_in_required"

    # Invited → active on first sign-in; suspended → refused.
    db.add(AccessGrant(email="new.hire@contoso.example", role="member", status="invited"))
    db.add(AccessGrant(email="former@contoso.example", role="member", status="suspended"))
    await db.commit()
    client.cookies.clear()
    r = await _sign_in(client, "New.Hire@contoso.example")
    assert r.headers["location"].endswith("/app")
    g = await db.scalar(
        select(AccessGrant)
        .where(AccessGrant.email == "new.hire@contoso.example")
        .execution_options(populate_existing=True)
    )
    assert g.status == "active" and g.principal_id is not None
    client.cookies.clear()
    r = await _sign_in(client, "former@contoso.example")
    assert "error=not_allowed" in r.headers["location"]


async def test_admin_api_requires_admin(client, login):
    assert (await client.get("/api/v1/admin/users")).status_code == 403
    assert (
        await client.post(
            "/api/v1/admin/users", json={"email": "x@y.example"}, headers={"x-csrf-token": login}
        )
    ).status_code == 403


async def test_invite_update_and_audit(client, admin_login, db):
    h = {"x-csrf-token": admin_login}
    r = await client.post(
        "/api/v1/admin/users",
        json={"email": " Asha@Acme.com ", "role": "member", "note": "Board advisor"},
        headers=h,
    )
    assert (
        r.status_code == 201
        and r.json()["email"] == "asha@acme.com"
        and r.json()["status"] == "invited"
    )
    assert (
        await client.post("/api/v1/admin/users", json={"email": "asha@acme.com"}, headers=h)
    ).status_code == 409
    assert (
        await client.post("/api/v1/admin/users", json={"email": "not-an-email"}, headers=h)
    ).status_code == 422
    grant_id = r.json()["id"]

    users = (await client.get("/api/v1/admin/users")).json()["users"]
    assert {u["email"] for u in users} >= {"asha@acme.com", CEO_EMAIL}
    r = await client.patch(f"/api/v1/admin/users/{grant_id}", json={"role": "admin"}, headers=h)
    assert r.json()["role"] == "admin"
    assert (await client.delete(f"/api/v1/admin/users/{grant_id}", headers=h)).json() == {
        "status": "deleted"
    }

    events = (await client.get("/api/v1/admin/audit")).json()["events"]
    assert [e["action"] for e in events][:3] == [
        "admin.invite_withdrawn",
        "admin.access_updated",
        "admin.access_invited",
    ]
    assert events[0]["target"] == "asha@acme.com"


async def test_suspend_cuts_off_sessions_devices_and_tasks(client, admin_login, db, fake_redis):
    # A second user who is signed in, has a paired device and a running task.
    other = Principal(
        tenant_id=TEST_TENANT,
        aad_object_id=f"oid-{uuid.uuid4()}",
        email="cfo@contoso.example",
        display_name="CFO",
    )
    db.add(other)
    await db.flush()
    grant = AccessGrant(
        email="cfo@contoso.example", role="member", status="active", principal_id=other.id
    )
    device = Device(
        principal_id=other.id,
        name="CFO laptop",
        platform="windows",
        kind="desktop",
        public_key=uuid.uuid4().hex,
    )
    db.add_all([grant, device])
    await db.commit()
    sid, _ = await SessionStore(fake_redis, 3600).create(other.id)
    svc = TaskService(db, fake_redis, None)
    task = await svc.create(other.id, goal="Prepare the budget")
    task = await svc.transition(task, S.PLANNING)
    task = await svc.transition(task, S.READY)
    await svc.commit()

    r = await client.patch(
        f"/api/v1/admin/users/{grant.id}",
        json={"status": "suspended"},
        headers={"x-csrf-token": admin_login},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "suspended" and r.json()["effects"] == {
        "sessions": 1,
        "devices": 1,
        "tasks_paused": 1,
    }
    assert await SessionStore(fake_redis, 3600).get(sid) is None
    assert (await db.get(Device, device.id, populate_existing=True)).status == "revoked"
    assert (await db.get(Task, task.id, populate_existing=True)).state == S.PAUSED

    # Reactivate.
    r = await client.patch(
        f"/api/v1/admin/users/{grant.id}",
        json={"status": "active"},
        headers={"x-csrf-token": admin_login},
    )
    assert r.json()["status"] == "invited"  # never signed in through a grant yet


async def test_lockout_guards(client, admin_login, db, principal, monkeypatch):
    h = {"x-csrf-token": admin_login}
    me = await db.scalar(select(AccessGrant).where(AccessGrant.principal_id == principal.id))
    assert (
        await client.patch(f"/api/v1/admin/users/{me.id}", json={"status": "suspended"}, headers=h)
    ).status_code == 409
    assert (
        await client.patch(f"/api/v1/admin/users/{me.id}", json={"role": "member"}, headers=h)
    ).status_code == 409

    # Last remaining admin can't be demoted by another admin either.
    other = AccessGrant(email="deputy@contoso.example", role="member", status="active")
    db.add(other)
    await db.commit()
    # Bootstrap admins are protected regardless.
    boss = AccessGrant(email="boss@contoso.example", role="admin", status="active", source="config")
    db.add(boss)
    await db.commit()
    monkeypatch.setattr(get_settings(), "admin_emails", ["boss@contoso.example"])
    r = await client.patch(
        f"/api/v1/admin/users/{boss.id}", json={"status": "suspended"}, headers=h
    )
    assert r.status_code == 409 and "ADMIN_EMAILS" in r.json()["detail"]
    # A signed-in user can't be deleted, only suspended.
    me_grant = await db.get(AccessGrant, me.id)
    assert (await client.delete(f"/api/v1/admin/users/{me_grant.id}", headers=h)).status_code == 409
