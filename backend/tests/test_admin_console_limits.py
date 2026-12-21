"""Admin console 2026-12-21: per-person monthly AI limits, top-ups, requests for more,
organisation settings, overview and usage history, devices, sessions and recordings."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.agent import allowance
from app.auth.principals import upsert_principal
from app.auth.sessions import SessionStore
from app.core import org_settings
from app.db.models import (
    AccessGrant,
    AuditLog,
    Conversation,
    ConversationMessage,
    Device,
    Meeting,
    Notification,
    OrgSetting,
    Recording,
    SourceItem,
)
from tests.conftest import TEST_TENANT
from tests.test_admin_access import admin_login, clean_grants  # noqa: F401  (fixtures)
from tests.test_auth import FakeMsalApp, fake_msal  # noqa: F401  (autouse fixture)


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """Celery tasks queued by the code under test (alerts, retries)."""
    calls: list[tuple[str, dict]] = []

    def fake_send(name, kwargs=None, **_):
        calls.append((name, kwargs or {}))

    monkeypatch.setattr("app.workers.celery_app.celery_app.send_task", fake_send)
    yield calls
    org_settings.clear_cache()


@pytest.fixture
async def member(db):
    p = await upsert_principal(
        db,
        tenant_id=TEST_TENANT,
        aad_object_id=f"oid-{uuid.uuid4()}",
        email=f"asha.{uuid.uuid4().hex[:6]}@contoso.example",
        display_name="Asha Rao",
    )
    grant = AccessGrant(email=p.email.lower(), role="member", status="active", principal_id=p.id)
    db.add(grant)
    await db.commit()
    return p, grant


async def _spend(db, principal_id, usd: float) -> None:
    """A chat reply on the organisation's key costing `usd` (Opus input at $4 per million)."""
    chat = Conversation(principal_id=principal_id, title="x")
    db.add(chat)
    await db.flush()
    db.add(
        ConversationMessage(
            conversation_id=chat.id,
            role="assistant",
            content=[],
            meta={
                "model": "claude-opus-5-5",
                "usage": {"input_tokens": int(usd / 4 * 1_000_000), "output_tokens": 0},
                "text": "ok",
                "provider": "org",
            },
        )
    )
    await db.commit()


async def _as(client, fake_redis, principal_id, admin=False) -> str:
    sid, data = await SessionStore(fake_redis, 3600).create(principal_id, admin=admin, mfa=admin)
    client.cookies.set("cos_session", sid)
    return data.csrf_token


async def test_limits_topups_and_requests(
    client,
    db,
    fake_redis,
    principal,
    admin_login,  # noqa: F811
    member,
    sent,
):
    person, grant = member
    admin_csrf = admin_login
    h = {"x-csrf-token": admin_csrf}

    mine = lambda body: next(p for p in body["people"] if p["grant_id"] == str(grant.id))  # noqa: E731
    r = await client.get("/api/v1/admin/allowances")
    assert r.status_code == 200, r.text
    assert mine(r.json())["source"] == "default" and mine(r.json())["cap_usd"] == 10

    r = await client.put(
        f"/api/v1/admin/users/{grant.id}/allowance",
        json={"mode": "custom", "amount_usd": 25, "reason": "heavy user"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["cap_usd"] == 25 and r.json()["source"] == "custom"
    bad = await client.put(
        f"/api/v1/admin/users/{grant.id}/allowance", json={"mode": "custom"}, headers=h
    )
    assert bad.status_code == 422

    await _spend(db, person.id, 26)
    await allowance.forget(fake_redis, person.id)  # spend is cached for a minute
    member_csrf = await _as(client, fake_redis, person.id)
    u = (await client.get("/api/v1/agent/usage")).json()["allowance"]
    assert u["reached"] is True and u["cap_usd"] == 25 and u["request"] is None
    # Crossing the limit queues the person's and the admins' alert once.
    assert [k["level"] for n, k in sent if n == "admin.allowance_alert"] == [100]

    ask = await client.post(
        "/api/v1/agent/allowance-requests",
        json={"amount_usd": 10, "reason": "board pack this week"},
        headers={"x-csrf-token": member_csrf},
    )
    assert ask.status_code == 201, ask.text
    again = await client.post(
        "/api/v1/agent/allowance-requests", json={}, headers={"x-csrf-token": member_csrf}
    )
    assert again.status_code == 409
    assert (await client.get("/api/v1/agent/usage")).json()["allowance"]["request"][
        "amount_usd"
    ] == 10
    assert (await client.get("/api/v1/admin/allowances")).status_code == 403  # members can't

    await _as(client, fake_redis, principal.id, admin=True)
    h = {
        "x-csrf-token": (
            await SessionStore(fake_redis, 3600).get(client.cookies["cos_session"])
        ).csrf_token
    }
    pending = (await client.get("/api/v1/admin/allowance-requests")).json()["requests"]
    [req] = [x for x in pending if x["grant_id"] == str(grant.id)]
    r = await client.post(
        f"/api/v1/admin/allowance-requests/{req['id']}/decide",
        json={"action": "topup", "note": "approved for the board pack"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["granted_usd"] == 10
    again = await client.post(
        f"/api/v1/admin/allowance-requests/{req['id']}/decide",
        json={"action": "decline"},
        headers=h,
    )
    assert again.status_code == 409

    state = (await client.get(f"/api/v1/admin/users/{grant.id}/allowance")).json()
    assert state["cap_usd"] == 35 and state["topup_usd"] == 10 and state["reached"] is False
    r = await client.post(
        f"/api/v1/admin/users/{grant.id}/allowance/topups",
        json={"amount_usd": 5, "reason": "travel week"},
        headers=h,
    )
    assert r.status_code == 201 and r.json()["cap_usd"] == 40
    assert [t["amount_usd"] for t in r.json()["topups"]] == [10, 5]

    r = await client.put(
        f"/api/v1/admin/users/{grant.id}/allowance", json={"mode": "none"}, headers=h
    )
    assert r.json()["source"] == "none" and r.json()["reached"] is False
    no = await client.post(
        f"/api/v1/admin/users/{grant.id}/allowance/topups", json={"amount_usd": 5}, headers=h
    )
    assert no.status_code == 409

    titles = list(
        await db.scalars(select(Notification.title).where(Notification.principal_id == person.id))
    )
    assert any("$10 more" in t for t in titles) and any("raised by $5" in t for t in titles)
    actions = set(
        await db.scalars(select(AuditLog.action).where(AuditLog.action.like("allowance.%")))
    )
    assert {
        "allowance.changed",
        "allowance.requested",
        "allowance.request_approved",
        "allowance.topup",
    } <= actions
    only = (await client.get("/api/v1/admin/audit?scope=all&action=allowance.")).json()["events"]
    assert only and all(e["action"].startswith("allowance.") for e in only)


async def test_organisation_settings(client, db, principal, admin_login):  # noqa: F811
    h = {"x-csrf-token": admin_login}
    keys = {s["key"] for s in (await client.get("/api/v1/admin/settings")).json()["settings"]}
    assert {"ai_monthly_cap_usd", "chat_work_only", "auto_record_skip_keywords"} <= keys
    try:
        r = await client.put(
            "/api/v1/admin/settings",
            json={
                "changes": {
                    "ai_monthly_cap_usd": 3,
                    "chat_work_only": False,
                    "auto_record_skip_keywords": ["HR", "hr", "  Payroll  review "],
                }
            },
            headers=h,
        )
        assert r.status_code == 200, r.text
        got = {s["key"]: s for s in r.json()["settings"]}
        assert got["ai_monthly_cap_usd"]["value"] == 3 and got["ai_monthly_cap_usd"]["overridden"]
        assert got["auto_record_skip_keywords"]["value"] == ["HR", "Payroll review"]
        assert org_settings.value("chat_work_only") is False
        from app.agent.prompts import system_prompt

        assert "Claude app" not in system_prompt(principal)  # work-only chat is off now

        for bad in ({"chat_work_only": "yes"}, {"ai_monthly_cap_usd": -1}, {"nope": 1}):
            assert (
                await client.put("/api/v1/admin/settings", json={"changes": bad}, headers=h)
            ).status_code == 422
        assert await db.scalar(
            select(AuditLog.id).where(AuditLog.action == "admin.settings_changed")
        )
        r = await client.put(
            "/api/v1/admin/settings",
            json={"changes": {"ai_monthly_cap_usd": None, "chat_work_only": None}},
            headers=h,
        )
        got = {s["key"]: s for s in r.json()["settings"]}
        assert (
            got["ai_monthly_cap_usd"]["value"] == 10 and not got["ai_monthly_cap_usd"]["overridden"]
        )
        assert org_settings.value("chat_work_only") is True
        assert "Claude app" in system_prompt(principal)
    finally:
        for row in await db.scalars(select(OrgSetting)):
            await db.delete(row)
        await db.commit()
        org_settings.clear_cache()


async def test_overview_and_usage_history(client, db, principal, admin_login, monkeypatch):  # noqa: F811
    from app.api.v1 import admin_console

    async def no_queue(settings, queue):
        return 0

    async def presence(db, redis):
        return "permission_missing"

    monkeypatch.setattr(admin_console, "_queue_length", no_queue)
    monkeypatch.setattr(admin_console, "_graph_presence", presence)
    await _spend(db, principal.id, 2)
    event = SourceItem(
        principal_id=principal.id,
        source="adhoc_meeting",
        external_id=f"x-{uuid.uuid4()}",
        occurred_at=datetime.now(timezone.utc),
        subject="Call",
        body_text="",
        content_hash=uuid.uuid4().hex,
        extra={},
    )
    db.add(event)
    await db.flush()
    db.add(
        Meeting(
            principal_id=principal.id,
            calendar_item_id=event.id,
            digest={"summary": "x", "model": "claude-opus-5-5", "usage": {"input_tokens": 250_000}},
            digest_generated_at=datetime.now(timezone.utc),
        )
    )
    await db.commit()

    o = (await client.get("/api/v1/admin/overview")).json()
    assert o["spend"]["this_month"]["parts"]["meetings"] == pytest.approx(1.0)
    assert o["spend"]["this_month"]["parts"]["chat"] >= 2
    assert o["health"]["teams_call_detection"] == "permission_missing"
    assert o["people"]["active"] >= 1 and "limits" in o and "recent_activity" in o

    h = (await client.get("/api/v1/admin/usage/history")).json()
    assert len(h["months"]) == 12 and h["current"] is True
    [me] = [p for p in h["people"] if p["principal_id"] == str(principal.id)]
    assert me["parts"]["meetings"] == pytest.approx(1.0) and me["allowance"]["source"] == "default"
    assert h["totals"]["daily"] and h["totals"]["by_model"][0]["model"] == "claude-opus-5-5"
    old = (await client.get(f"/api/v1/admin/usage/history?month={h['months'][3]}")).json()
    assert old["current"] is False and old["people"] == []
    assert (await client.get("/api/v1/admin/usage/history?month=2026-13")).status_code == 422


async def test_devices_sessions_and_recordings(
    client,
    db,
    fake_redis,
    admin_login,  # noqa: F811
    member,
    sent,
):
    person, grant = member
    h = {"x-csrf-token": admin_login}
    admin_cookie = client.cookies["cos_session"]
    await SessionStore(fake_redis, 3600).create(person.id)  # the member is signed in somewhere
    sec = (await client.get("/api/v1/admin/security")).json()["people"]
    [row] = [p for p in sec if p["grant_id"] == str(grant.id)]
    assert row["sessions"] == 1 and row["mfa_enabled"] is False

    out = await client.post(f"/api/v1/admin/users/{grant.id}/sign-out", headers=h)
    assert out.status_code == 200 and out.json()["sessions"] == 1
    assert client.cookies["cos_session"] == admin_cookie

    device = Device(
        principal_id=person.id,
        name="Asha's laptop",
        platform="linux",
        kind="desktop",
        public_key=uuid.uuid4().hex + uuid.uuid4().hex[:20],
        status="active",
    )
    db.add(device)
    rec = Recording(
        principal_id=person.id,
        origin="upload",
        title="Secret board meeting",
        status="failed",
        error="RuntimeError: decoder",
        started_at=datetime.now(timezone.utc),
        chunks=[0],
    )
    db.add(rec)
    await db.commit()
    devices = (await client.get(f"/api/v1/admin/users/{grant.id}/devices")).json()["devices"]
    assert [d["name"] for d in devices] == ["Asha's laptop"]
    r = await client.post(f"/api/v1/admin/devices/{device.id}/revoke", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "revoked"

    listed = (await client.get("/api/v1/admin/recordings")).json()["recordings"]
    [mine] = [x for x in listed if x["id"] == str(rec.id)]
    assert mine["can_retry"] is True and "title" not in mine  # titles are not shown
    r = await client.post(f"/api/v1/admin/recordings/{rec.id}/retry", headers=h)
    assert r.status_code == 200, r.text
    assert ("recordings.transcribe", {"recording_id": str(rec.id)}) in sent
    await db.refresh(rec)
    assert rec.status == "uploaded" and rec.error is None
    again = await client.post(f"/api/v1/admin/recordings/{rec.id}/retry", headers=h)
    assert again.status_code == 409
    actions = set(await db.scalars(select(AuditLog.action).where(AuditLog.action.like("admin.%"))))
    assert {"admin.signed_out", "admin.device_revoked", "admin.recording_retried"} <= actions
