# ruff: noqa: E501, S105, S106
"""Desktop-only members: password pairing, device-bound sessions via handoff, and enforcement."""

import base64
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import delete, select

from app.auth.passwords import hash_password
from app.auth.sessions import SessionStore
from app.core.config import get_settings
from app.db.models import AccessGrant, Device

PW = "Desk-top-pass-1"

DESKTOP_UA = {"user-agent": "Mozilla/5.0 ChiefOfStaffDesktop/0.5.0"}


@pytest.fixture(autouse=True)
async def clean_grants(db):
    await db.execute(delete(AccessGrant))
    await db.commit()
    yield
    await db.rollback()
    await db.execute(delete(AccessGrant))
    await db.commit()


@pytest.fixture
def desktop_mode(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "password_login_enabled", True)
    monkeypatch.setattr(s, "desktop_only_members", True)
    monkeypatch.setattr(s, "admin_emails", [])
    return s


def _keypair():
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return key, base64.b64encode(raw).decode()


async def _member(db, email="member@acme.example", role="member", status="active"):
    db.add(AccessGrant(email=email, role=role, status=status, password_hash=hash_password(PW)))
    await db.commit()


def _pair_body(email, password, pub):
    return {
        "email": email,
        "password": password,
        "name": "Laptop",
        "platform": "linux",
        "kind": "desktop",
        "public_key": pub,
        "app_version": "0.2.0",
    }


async def _device_token(client, device_id, key):
    nonce = (await client.post(f"/api/v1/devices/{device_id}/challenge")).json()["nonce"]
    sig = base64.b64encode(key.sign(f"cos-device-auth:{device_id}:{nonce}".encode())).decode()
    return (
        await client.post(
            f"/api/v1/devices/{device_id}/token", json={"nonce": nonce, "signature": sig}
        )
    ).json()["access_token"]


async def test_password_pairing_rules(client, db, desktop_mode, fake_redis):
    await _member(db)
    _, pub = _keypair()
    assert (
        await client.post(
            "/api/v1/devices/pair-password",
            json=_pair_body("member@acme.example", "wrong-pass-1", pub),
        )
    ).status_code == 401
    r = await client.post(
        "/api/v1/devices/pair-password", json=_pair_body(" Member@Acme.example ", PW, pub)
    )
    assert r.status_code == 201
    device = await db.get(Device, uuid.UUID(r.json()["device_id"]))
    assert device.status == "active" and device.name == "Laptop"

    await _member(db, "gone@acme.example", status="suspended")
    assert (
        await client.post(
            "/api/v1/devices/pair-password", json=_pair_body("gone@acme.example", PW, pub)
        )
    ).status_code == 403
    desktop_mode.password_login_enabled = False
    assert (
        await client.post(
            "/api/v1/devices/pair-password", json=_pair_body("member@acme.example", PW, pub)
        )
    ).status_code == 404


async def test_handoff_opens_device_bound_session_and_enforcement(
    client, db, desktop_mode, fake_redis
):
    await _member(db)
    key, pub = _keypair()
    device_id = (
        await client.post(
            "/api/v1/devices/pair-password", json=_pair_body("member@acme.example", PW, pub)
        )
    ).json()["device_id"]

    # In a browser the member can sign in, but may only reach auth endpoints.
    r = await client.post(
        "/api/v1/auth/password", json={"email": "member@acme.example", "password": PW}
    )
    assert r.status_code == 200
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["client"] == "web" and me["desktop_only"] is True
    assert (await client.get("/api/v1/agent/briefing")).status_code == 403
    assert (await client.get("/api/v1/agent/briefing")).json()["detail"] == "desktop_app_required"
    assert (await client.get("/api/v1/chat/conversations")).status_code == 403

    # The desktop runtime exchanges its device token for a one-time link.
    client.cookies.clear()
    assert (await client.post(f"/api/v1/devices/{device_id}/session-handoff")).status_code == 401
    token = await _device_token(client, device_id, key)
    r = await client.post(
        f"/api/v1/devices/{device_id}/session-handoff", headers={"authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200 and r.json()["expires_in"] == 60
    url = r.json()["url"]
    code = url.split("code=")[1]
    assert url.startswith(f"{desktop_mode.public_base_url}/api/v1/auth/desktop?code=")
    r = await client.get("/api/v1/auth/desktop", params={"code": code}, headers=DESKTOP_UA)
    assert r.status_code == 302 and r.headers["location"].endswith("/app")
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["client"] == "desktop" and me["desktop_only"] is False
    assert (await client.get("/api/v1/agent/briefing")).status_code == 200

    # Single use.
    client.cookies.clear()
    r = await client.get("/api/v1/auth/desktop", params={"code": code}, headers=DESKTOP_UA)
    assert "error=desktop_link_invalid" in r.headers["location"]


async def test_handoff_accepts_the_android_app_but_not_a_plain_browser(
    client, db, desktop_mode, fake_redis
):
    await _member(db)
    key, pub = _keypair()
    body = {**_pair_body("member@acme.example", PW, pub), "platform": "android", "kind": "mobile"}
    device_id = (await client.post("/api/v1/devices/pair-password", json=body)).json()["device_id"]

    async def link() -> str:
        token = await _device_token(client, device_id, key)
        r = await client.post(
            f"/api/v1/devices/{device_id}/session-handoff",
            headers={"authorization": f"Bearer {token}"},
        )
        return r.json()["url"].split("code=")[1]

    browser = {"user-agent": "Mozilla/5.0 (Linux; Android 15) Chrome/131.0 Mobile Safari/537.36"}
    r = await client.get("/api/v1/auth/desktop", params={"code": await link()}, headers=browser)
    assert "error=desktop_link_invalid" in r.headers["location"]

    client.cookies.clear()
    android = {"user-agent": browser["user-agent"] + " ChiefOfStaffMobile/0.1.0"}
    r = await client.get("/api/v1/auth/desktop", params={"code": await link()}, headers=android)
    assert r.status_code == 302 and r.headers["location"].endswith("/app")
    assert (await client.get("/api/v1/auth/me")).json()["client"] == "desktop"


async def test_handoff_rejects_other_or_revoked_devices(
    client, db, desktop_mode, fake_redis, principal
):
    await _member(db)
    key, pub = _keypair()
    device_id = (
        await client.post(
            "/api/v1/devices/pair-password", json=_pair_body("member@acme.example", PW, pub)
        )
    ).json()["device_id"]
    token = await _device_token(client, device_id, key)
    other = uuid.uuid4()
    assert (
        await client.post(
            f"/api/v1/devices/{other}/session-handoff", headers={"authorization": f"Bearer {token}"}
        )
    ).status_code == 403

    # Revoking the device ends sessions opened through it.
    code = (
        (
            await client.post(
                f"/api/v1/devices/{device_id}/session-handoff",
                headers={"authorization": f"Bearer {token}"},
            )
        )
        .json()["url"]
        .split("code=")[1]
    )
    await client.get("/api/v1/auth/desktop", params={"code": code}, headers=DESKTOP_UA)
    csrf = (await client.get("/api/v1/auth/me")).json()["csrf_token"]
    r = await client.delete(f"/api/v1/devices/{device_id}", headers={"x-csrf-token": csrf})
    assert r.status_code == 200
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_admins_keep_the_website(client, db, desktop_mode, fake_redis):
    await _member(db, "boss@acme.example", role="admin")
    await client.post("/api/v1/auth/password", json={"email": "boss@acme.example", "password": PW})
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["role"] == "admin" and me["desktop_only"] is False
    assert (await client.get("/api/v1/admin/users")).status_code == 200
    assert (await client.get("/api/v1/agent/briefing")).status_code == 200


async def test_role_change_signs_the_person_out(client, db, desktop_mode, fake_redis):
    await _member(db, "boss@acme.example", role="admin")
    await _member(db, "deputy@acme.example", role="admin")
    # deputy signs in on the web as an admin
    await client.post(
        "/api/v1/auth/password", json={"email": "deputy@acme.example", "password": PW}
    )
    deputy_cookie = client.cookies.get("cos_session")
    client.cookies.clear()
    await client.post("/api/v1/auth/password", json={"email": "boss@acme.example", "password": PW})
    csrf = (await client.get("/api/v1/auth/me")).json()["csrf_token"]
    deputy = await db.scalar(select(AccessGrant).where(AccessGrant.email == "deputy@acme.example"))
    r = await client.patch(
        f"/api/v1/admin/users/{deputy.id}", json={"role": "member"}, headers={"x-csrf-token": csrf}
    )
    assert r.status_code == 200 and r.json()["effects"]["sessions"] == 1
    assert await SessionStore(fake_redis, 3600).get(deputy_cookie) is None


def test_off_by_default():
    assert get_settings().desktop_only_members is False
