# ruff: noqa: E501, S105, S106
"""Security hardening: two-step verification, step-up, session limits, lockout per address,
encryption at rest for documents, admin reset limits."""

import base64
import time
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import delete, select

from app.auth import mfa
from app.auth.passwords import (
    MAX_FAILURES,
    WeakPassword,
    check_policy,
    locked_out,
    record_failure,
)
from app.auth.sessions import SessionStore
from app.cli import set_password
from app.core.config import get_settings
from app.db.models import AccessGrant, Document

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
def secure(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "password_login_enabled", True)
    monkeypatch.setattr(s, "admin_emails", ["boss@acme.example"])
    monkeypatch.setattr(s, "mfa_required_for", "admins")
    return s


class Clock:
    """Controls the time the TOTP checks see."""

    def __init__(self, monkeypatch):
        self.now = 1_800_000_000.0
        monkeypatch.setattr(mfa.time, "time", lambda: self.now)

    def code(self, secret: str) -> str:
        return mfa.totp(secret, mfa.current_step(self.now))

    def tick(self, steps: int = 1) -> None:
        self.now += 30 * steps


async def _password(client, email, password=PW):
    return await client.post("/api/v1/auth/password", json={"email": email, "password": password})


async def _csrf(client):
    return {"x-csrf-token": (await client.get("/api/v1/auth/me")).json()["csrf_token"]}


async def _enrol(client, clock):
    h = await _csrf(client)
    setup = (await client.post("/api/v1/auth/mfa/setup", headers=h)).json()
    assert setup["otpauth_uri"].startswith("otpauth://totp/") and "<svg" in setup["qr_svg"]
    r = await client.post("/api/v1/auth/mfa/enable", json={"code": clock.code(setup["secret"])}, headers=h)
    assert r.status_code == 200, r.text
    return setup["secret"], r.json()["recovery_codes"]


def test_totp_matches_rfc6238_and_refuses_replay():
    secret = base64.b32encode(b"12345678901234567890").decode()
    # RFC 6238 appendix B, SHA-1, T=59s: 94287082 (8 digits) -> last 6 digits.
    assert mfa.totp(secret, 59 // 30) == "287082"
    step = mfa.match_step(secret, "287082", after=None, now=59)
    assert step == 1
    assert mfa.match_step(secret, "287082", after=step, now=59) is None  # used once only
    assert mfa.match_step(secret, "000000", after=None, now=59) is None


async def test_admin_must_set_up_two_step_and_then_needs_the_code(client, db, secure, monkeypatch):
    clock = Clock(monkeypatch)
    await set_password("boss@acme.example", PW)
    r = await _password(client, "boss@acme.example")
    assert r.json() == {"status": "ok"}
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["mfa_setup_required"] is True and me["mfa_enabled"] is False
    # Until it is set up, only the sign-in endpoints work.
    blocked = await client.get("/api/v1/admin/users")
    assert blocked.status_code == 403 and blocked.json()["detail"] == "mfa_setup_required"

    secret, recovery = await _enrol(client, clock)
    assert len(recovery) == 10 and len(set(recovery)) == 10
    assert (await client.get("/api/v1/admin/users")).status_code == 200
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == "boss@acme.example"))
    await db.refresh(grant)
    assert secret.encode() not in grant.mfa_secret  # stored encrypted
    assert all(code not in str(grant.mfa_recovery) for code in recovery)  # only hashes

    # Signing in again now takes the password and then a code.
    client.cookies.clear()
    clock.tick()
    r = await _password(client, "boss@acme.example")
    assert r.json()["status"] == "mfa_required" and "cos_session" not in r.cookies
    challenge = r.json()["challenge"]
    bad = await client.post("/api/v1/auth/password/verify", json={"challenge": challenge, "code": "123456"})
    assert bad.status_code == 401
    good = await client.post(
        "/api/v1/auth/password/verify", json={"challenge": challenge, "code": clock.code(secret)}
    )
    assert good.status_code == 200 and good.json() == {"status": "ok"}
    assert (await client.get("/api/v1/auth/me")).json()["mfa_setup_required"] is False

    # The same code cannot be used again (replay); a recovery code works exactly once.
    client.cookies.clear()
    again = (await _password(client, "boss@acme.example")).json()["challenge"]
    replay = await client.post(
        "/api/v1/auth/password/verify", json={"challenge": again, "code": clock.code(secret)}
    )
    assert replay.status_code == 401
    ok = await client.post(
        "/api/v1/auth/password/verify", json={"challenge": again, "code": recovery[0].lower()}
    )
    assert ok.status_code == 200
    client.cookies.clear()
    third = (await _password(client, "boss@acme.example")).json()["challenge"]
    assert (
        await client.post("/api/v1/auth/password/verify", json={"challenge": third, "code": recovery[0]})
    ).status_code == 401

    # Required for admins: it cannot be turned off.
    clock.tick()
    good = await client.post(
        "/api/v1/auth/password/verify", json={"challenge": third, "code": clock.code(secret)}
    )
    assert good.status_code == 200
    h = await _csrf(client)
    clock.tick()
    off = await client.post("/api/v1/auth/mfa/disable", json={"code": clock.code(secret)}, headers=h)
    assert off.status_code == 409


async def test_challenge_is_single_purpose_and_limited(client, secure, monkeypatch):
    clock = Clock(monkeypatch)
    await set_password("boss@acme.example", PW)
    await _password(client, "boss@acme.example")
    secret, _ = await _enrol(client, clock)
    client.cookies.clear()
    challenge = (await _password(client, "boss@acme.example")).json()["challenge"]
    for _ in range(mfa.CHALLENGE_ATTEMPTS):
        await client.post("/api/v1/auth/password/verify", json={"challenge": challenge, "code": "000000"})
    clock.tick()
    r = await client.post(
        "/api/v1/auth/password/verify", json={"challenge": challenge, "code": clock.code(secret)}
    )
    assert r.status_code in (401, 429)  # challenge burnt (or account throttled)


async def test_step_up_for_admin_changes(client, db, secure, fake_redis, monkeypatch):
    clock = Clock(monkeypatch)
    await set_password("boss@acme.example", PW)
    await _password(client, "boss@acme.example")
    secret, _ = await _enrol(client, clock)
    h = await _csrf(client)
    assert (
        await client.post("/api/v1/admin/users", json={"email": "ea@acme.example"}, headers=h)
    ).status_code == 201

    # Age the session's last sign-in beyond the step-up window.
    store = SessionStore(fake_redis, 3600, 1800)
    sid = client.cookies.get("cos_session")
    data = await store.get(sid)
    from dataclasses import replace

    await store.update(sid, replace(data, auth_at=time.time() - 3600))
    r = await client.post("/api/v1/admin/users", json={"email": "pa@acme.example"}, headers=h)
    assert r.status_code == 401 and r.json()["detail"] == "reauth_required"
    assert (await client.get("/api/v1/auth/reauth")).json() == {"password": True, "code": True}
    clock.tick()
    wrong = await client.post("/api/v1/auth/reauth", json={"password": "nope-nope-nope", "code": clock.code(secret)}, headers=h)
    assert wrong.status_code == 401
    clock.tick()
    ok = await client.post("/api/v1/auth/reauth", json={"password": PW, "code": clock.code(secret)}, headers=h)
    assert ok.status_code == 200
    assert (
        await client.post("/api/v1/admin/users", json={"email": "pa@acme.example"}, headers=h)
    ).status_code == 201


async def test_admin_cannot_reset_both_factors(client, db, secure, monkeypatch):
    clock = Clock(monkeypatch)
    await set_password("boss@acme.example", PW)
    await _password(client, "boss@acme.example")
    await _enrol(client, clock)
    h = await _csrf(client)
    member = (
        await client.post("/api/v1/admin/users", json={"email": "ea@acme.example", "password": "First-pass-77x"}, headers=h)
    ).json()
    both = await client.patch(
        f"/api/v1/admin/users/{member['id']}", json={"password": "Second-pass-88x", "reset_mfa": True}, headers=h
    )
    assert both.status_code == 409
    assert (
        await client.patch(f"/api/v1/admin/users/{member['id']}", json={"password": "Second-pass-88x"}, headers=h)
    ).status_code == 200
    # Within 24 hours the other factor can't also be reset by an admin.
    assert (
        await client.patch(f"/api/v1/admin/users/{member['id']}", json={"reset_mfa": True}, headers=h)
    ).status_code == 409
    boss = next(u for u in (await client.get("/api/v1/admin/users")).json()["users"] if u["email"] == "boss@acme.example")
    assert boss["mfa_enabled"] is True


async def test_desktop_pairing_needs_the_code(client, secure, monkeypatch):
    clock = Clock(monkeypatch)
    await set_password("boss@acme.example", PW)
    await _password(client, "boss@acme.example")
    secret, _ = await _enrol(client, clock)
    client.cookies.clear()
    pub = base64.b64encode(
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode()
    body = {"email": "boss@acme.example", "password": PW, "name": "Laptop", "platform": "linux", "kind": "desktop", "public_key": pub}
    r = await client.post("/api/v1/devices/pair-password", json=body)
    assert r.status_code == 401 and r.json()["detail"] == "mfa_required"
    r = await client.post("/api/v1/devices/pair-password", json={**body, "code": "000000"})
    assert r.status_code == 401 and r.json()["detail"] == "wrong code"
    clock.tick()
    r = await client.post("/api/v1/devices/pair-password", json={**body, "code": clock.code(secret)})
    assert r.status_code == 201


async def test_sessions_end_when_idle_and_at_absolute_limit(fake_redis, monkeypatch):
    import app.auth.sessions as sessions_mod

    now = [1_800_000_000.0]
    monkeypatch.setattr(sessions_mod.time, "time", lambda: now[0])
    store = SessionStore(fake_redis, ttl_seconds=3600, idle_seconds=600)
    sid, _ = await store.create(uuid.uuid4())
    assert 0 < await fake_redis.ttl(sessions_mod._key(sid)) <= 600  # idle window, not 12 h
    # Used regularly, it lives until the absolute limit and no longer.
    for _ in range(5):
        now[0] += 590
        assert await store.get(sid) is not None
    now[0] += 700  # past 3600 s since creation
    assert await store.get(sid) is None
    assert await store.get("x" * 500) is None


async def test_browser_workspace_sessions_skip_the_idle_limit(fake_redis, monkeypatch):
    """Since 2026-12-23 a browser workspace stays signed in while open (it records Teams calls);
    admin console and desktop sessions still end when idle, and all at the absolute limit."""
    import app.auth.sessions as sessions_mod

    now = [1_800_000_000.0]
    monkeypatch.setattr(sessions_mod.time, "time", lambda: now[0])
    store = SessionStore(fake_redis, ttl_seconds=3600, idle_seconds=600, idle_browser_members=False)
    member, _ = await store.create(uuid.uuid4())
    admin, _ = await store.create(uuid.uuid4(), admin=True, mfa=True)
    desktop, _ = await store.create(uuid.uuid4(), device_id=uuid.uuid4())
    assert 600 < await fake_redis.ttl(sessions_mod._key(member)) <= 3600
    assert 0 < await fake_redis.ttl(sessions_mod._key(admin)) <= 600
    assert 0 < await fake_redis.ttl(sessions_mod._key(desktop)) <= 600
    now[0] += 3601
    assert await store.get(member) is None  # the absolute limit still applies


async def test_me_tells_the_browser_when_to_sign_out(client, fake_redis, principal, login):
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["client"] == "web" and me["idle_minutes"] == 0  # browser workspace: never idle
    sid, _ = await SessionStore(fake_redis, 3600).create(principal.id, device_id=uuid.uuid4())
    client.cookies.set("cos_session", sid)
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["client"] == "desktop" and me["idle_minutes"] == get_settings().session_idle_minutes


async def test_lockout_is_per_address(fake_redis):
    for _ in range(MAX_FAILURES):
        await record_failure(fake_redis, "ceo@acme.example", "203.0.113.9")
    assert await locked_out(fake_redis, "ceo@acme.example", "203.0.113.9")
    # Someone guessing from elsewhere doesn't lock the real person out.
    assert not await locked_out(fake_redis, "ceo@acme.example", "198.51.100.7")


def test_password_policy():
    for weak in ["short", "Password@2026", "P@ssw0rd!2026", "Welcome@123456", "aaaaaaaaaaaaaa"]:
        with pytest.raises(WeakPassword):
            check_policy(weak)
    with pytest.raises(WeakPassword):
        check_policy("priya.k-2026-xyz!", email="priya.k@acme.example")
    check_policy("Kx9#mQ2v!Lp4zz")


@pytest.fixture
def docs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "docs"))
    return tmp_path / "docs"


async def test_documents_are_encrypted_at_rest(client, login, db, docs_dir):
    h = {"x-csrf-token": login}
    secret_text = b"Board approves acquisition of Contoso for 40M"
    r = await client.post("/api/v1/documents", files={"file": ("deal.txt", secret_text)}, headers=h)
    assert r.status_code == 201, r.text
    doc = await db.get(Document, uuid.UUID(r.json()["id"]))
    raw = (docs_dir / doc.storage_key).read_bytes()
    assert raw.startswith(b"COSDOC1") and secret_text not in raw
    dl = await client.get(f"/api/v1/documents/{doc.id}/file")
    assert dl.content == secret_text
    assert dl.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in dl.headers["content-security-policy"]
    # A file moved under another document's name fails authentication.
    other = await client.post("/api/v1/documents", files={"file": ("b.txt", b"other text here")}, headers=h)
    other_doc = await db.get(Document, uuid.UUID(other.json()["id"]))
    (docs_dir / other_doc.storage_key).write_bytes(raw)
    assert (await client.get(f"/api/v1/documents/{other_doc.id}/file")).status_code == 410


async def test_api_responses_carry_security_headers(client):
    r = await client.get("/api/v1/auth/methods")
    assert r.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_audit_chain_is_keyed_and_cannot_fall_back():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.audit.writer import (
        GENESIS_HASH,
        _record,
        compute_hash,
        compute_keyed_hash,
        verify_chain,
    )

    def row(i, prev, keyed=True):
        r = SimpleNamespace(
            id=i, ts=datetime(2026, 11, 30, tzinfo=timezone.utc), principal_id=None,
            actor_type="system", actor_id="t", action=f"a{i}", target=None, details={},
            correlation_id=None, prev_hash=prev,
        )
        rec = _record(r)
        r.hash = compute_keyed_hash(prev, rec) if keyed else compute_hash(prev, rec)
        return r

    old = row(1, GENESIS_HASH, keyed=False)  # written before keying: still verifies
    new = row(2, old.hash)
    assert new.hash != compute_hash(old.hash, _record(new))
    assert verify_chain([old, new]) is None
    forged = row(3, new.hash, keyed=False)  # without the key, a forged row breaks the chain
    assert verify_chain([old, new, forged]) == 3
