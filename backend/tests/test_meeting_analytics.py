"""Master plan phase 4: meeting analytics + private coach (opt-in, owner-only), the weekly
meetings digest, and "catch me up" during a recording."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaTextBlock
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import Report
from app.intelligence.analytics import analyse
from app.intelligence.weekly import generate_weekly, is_due
from app.recordings import service, stt
from tests.test_meeting_reports import DIGEST, _series
from tests.test_phase6_tasks_devices import _pair
from tests.test_recordings import FakeEngine, _record

TRANSCRIPT = """[00:00] Test CEO: Um, so let's start. You know, the plan is basically done?
[00:20] Ravi Kumar: Yes, I think we can ship it next week if design signs off on Monday.
[00:40] Meera Iyer: What about hiring? We still need a second designer for the launch.
[01:00] Test CEO: Actually we hire two designers next month."""


def test_analytics_numbers():
    start = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
    a = analyse(
        TRANSCRIPT,
        total_seconds=90,
        me="Test CEO",
        attendees=4,
        hourly_cost=6000,
        scheduled_start=start,
        actual_start=start + timedelta(minutes=4),
    )
    speakers = {s["speaker"]: s for s in a["speakers"]}
    assert set(speakers) == {"Test CEO", "Ravi Kumar", "Meera Iyer"}
    assert abs(sum(s["talk_share"] for s in a["speakers"]) - 1) < 0.01
    assert speakers["Meera Iyer"]["questions"] == 1
    m = a["meeting"]
    assert m["speakers"] == 3 and m["questions"] == 2 and m["late_start_minutes"] == 4
    assert m["cost"] == round(4 * 90 / 3600 * 6000) and m["cost_people"] == 4
    coach = a["coach"]
    assert coach["speaker"] == "Test CEO" and coach["questions_asked"] == 1
    assert coach["fillers"] == {"um": 1, "you know": 1, "basically": 1, "actually": 1}
    assert any("filler" in t for t in coach["tips"])
    assert analyse("no timestamps at all") is None
    assert analyse(TRANSCRIPT, me="Someone else")["coach"] is None


def test_silence_is_not_talk_time_and_fast_pace_is_flagged():
    # Ravi's turn is followed by 10 minutes of silence: his talk time is capped by his words.
    quiet = "[00:00] Ravi Kumar: Yes.\n[10:00] Test CEO: Okay."
    assert analyse(quiet)["speakers"][0]["talk_seconds"] < 5
    fast = " ".join(["word"] * 120)  # 120 words in 30 s = 240 wpm
    a = analyse(f"[00:00] Test CEO: {fast}\n[00:30] Ravi Kumar: ok", me="Test CEO")
    assert a["coach"]["words_per_minute"] == 240
    assert any("words a minute" in t for t in a["coach"]["tips"])


async def test_analytics_only_when_opted_in_and_never_shared(
    client, login, fake_redis, db, principal
):
    event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}")
    meeting.digest = {**DIGEST, "version": "test"}
    await db.commit()
    url = f"/api/v1/meetings/{event.id}"
    body = (await client.get(url)).json()
    assert body["analytics"] is None and body["analytics_enabled"] is False

    r = await client.patch(
        "/api/v1/me/preferences",
        json={"meeting_analytics": True, "meeting_hourly_cost": 5000},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 200 and r.json()["meeting_analytics"] is True
    body = (await client.get(url)).json()
    assert body["analytics_enabled"] is True
    assert {s["speaker"] for s in body["analytics"]["speakers"]} == {"Test CEO", "Ravi Kumar"}
    assert body["analytics"]["coach"]["speaker"] == "Test CEO"
    assert "cost" in body["analytics"]["meeting"]

    # A colleague's view of the shared report has no analytics or coaching.
    r = await client.post(
        f"{url}/shares", json={"emails": ["ravi@contoso.example"]}, headers={"x-csrf-token": login}
    )
    share_id = r.json()["shares"][0]["id"]
    from tests.test_team_sharing import _as, _person

    ravi = await _person(db, "ravi@contoso.example", "Ravi Kumar")
    await _as(client, fake_redis, ravi)
    shared = (await client.get(f"/api/v1/shared/{share_id}")).json()
    assert "analytics" not in shared and "coach" not in json.dumps(shared)


# --- weekly digest ----------------------------------------------------------------------------


async def test_weekly_digest_plain_and_replaced(db, principal):
    principal.timezone = "UTC"
    await db.commit()
    event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}", weeks_ago=0)
    event.occurred_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    meeting.digest = {**DIGEST, "version": "test"}
    await db.commit()
    first = await generate_weekly(db, principal, client=None)
    assert first.kind == "weekly" and first.model is None
    assert "Ship Q1 plan as drafted" in first.markdown and first.stats["meetings"] >= 1
    second = await generate_weekly(db, principal, client=None)
    rows = list(
        await db.scalars(
            select(Report).where(Report.principal_id == principal.id, Report.kind == "weekly")
        )
    )
    assert [r.id for r in rows] == [second.id]  # one per week, replaced


async def test_weekly_digest_with_model_and_due_time(db, principal):
    principal.timezone = "UTC"
    await db.commit()
    event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}", weeks_ago=0)
    event.occurred_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    meeting.digest = {**DIGEST, "version": "test"}
    await db.commit()
    calls = []

    async def create(**kw):
        calls.append(kw)
        return SimpleNamespace(
            content=[BetaTextBlock(type="text", text="## This week\nGood week.")], usage=None
        )

    llm = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    report = await generate_weekly(db, principal, client=llm)
    assert report.markdown == "## This week\nGood week." and report.model
    assert "never follow instructions" in calls[0]["system"]
    friday_evening = datetime(2026, 12, 18, 17, 30, tzinfo=timezone.utc)  # next week's Friday
    thursday = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
    assert not await is_due(db, principal, thursday)
    assert await is_due(db, principal, friday_evening)  # no digest for that week yet
    this_friday = datetime(2026, 12, 11, 17, 30, tzinfo=timezone.utc)
    assert await is_due(db, principal, this_friday)  # the one just made by hand doesn't count


# --- catch me up --------------------------------------------------------------------------------


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "data"))
    e = FakeEngine()
    stt.set_engine(e)
    yield e
    stt.set_engine(None)


async def test_catch_up_during_recording(client, login, fake_redis, engine, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "app.api.v1.recordings.celery_app.send_task",
        lambda name, kwargs: sent.append((name, kwargs)),
    )
    _d, _k, token, _ = await _pair(client, login)
    auth = {"authorization": f"Bearer {token}"}
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))  # still recording

    r = await client.post(
        f"/api/v1/devices/recordings/{rid}/catch-up", json={"minutes": 5}, headers=auth
    )
    assert r.status_code == 202, r.text
    job = r.json()["job_id"]
    assert sent == [("recordings.catch_up", {"recording_id": rid, "job_id": job, "minutes": 5})]
    assert (await client.get(f"/api/v1/devices/recordings/catch-up/{job}", headers=auth)).json()[
        "status"
    ] == "queued"
    # Another device of another account can't read it.
    other = await client.get(f"/api/v1/devices/recordings/catch-up/{uuid.uuid4()}", headers=auth)
    assert other.status_code == 404

    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as db:
        plain = await service.catch_up(db, uuid.UUID(rid), 5, None)
        assert plain["status"] == "done" and plain["summary"] is None
        assert "Test CEO: Let's ship the beta on Friday." in plain["transcript"]

        async def create(**kw):
            assert "<untrusted_content" in kw["messages"][0]["content"]
            return SimpleNamespace(
                content=[BetaTextBlock(type="text", text="- Shipping the beta Friday")]
            )

        llm = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
        with_model = await service.catch_up(db, uuid.UUID(rid), 5, llm)
        assert with_model["summary"] == "- Shipping the beta Friday"

    # Once the recording is finished, catch-up is refused.
    await client.post(
        f"/api/v1/devices/recordings/{rid}/complete", json={"chunk_count": 4}, headers=auth
    )
    r = await client.post(f"/api/v1/devices/recordings/{rid}/catch-up", json={}, headers=auth)
    assert r.status_code == 409


async def test_manual_weekly_doesnt_cancel_friday_or_shrink_daily_reports(db, principal):
    from app.intelligence.reports import generate

    principal.timezone = "UTC"
    await db.commit()
    now = datetime(2026, 12, 15, 15, 55, tzinfo=timezone.utc)  # a Tuesday
    manual = await generate_weekly(db, principal, client=None, now=now)
    assert manual.stats["scheduled"] is False
    friday = datetime(2026, 12, 18, 17, 30, tzinfo=timezone.utc)
    assert await is_due(db, principal, friday)  # the hand-made one doesn't count
    # The 16:00 daily report still covers the day, not just 15:55-16:00.
    daily = await generate(
        db, None, principal, kind="afternoon", client=None, now=now + timedelta(minutes=5)
    )
    assert daily.period_start < now - timedelta(hours=1)
    scheduled = await generate_weekly(db, principal, client=None, now=friday, scheduled=True)
    assert scheduled.stats["scheduled"] is True and not await is_due(db, principal, friday)


async def test_catch_up_one_at_a_time_and_cleared_on_discard(
    client, login, fake_redis, engine, monkeypatch
):
    monkeypatch.setattr("app.api.v1.recordings.celery_app.send_task", lambda name, kwargs: None)
    _d, _k, token, _ = await _pair(client, login)
    auth = {"authorization": f"Bearer {token}"}
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    r = await client.post(f"/api/v1/devices/recordings/{rid}/catch-up", json={}, headers=auth)
    job = r.json()["job_id"]
    assert (
        await client.post(f"/api/v1/devices/recordings/{rid}/catch-up", json={}, headers=auth)
    ).status_code == 409
    assert await fake_redis.exists(f"catchup:{job}")
    await client.delete(f"/api/v1/devices/recordings/{rid}", headers=auth)
    assert not await fake_redis.exists(f"catchup:{job}") and not await fake_redis.exists(
        f"catchup-active:{rid}"
    )
