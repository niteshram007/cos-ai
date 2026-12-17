"""Auto-record: the meeting schedule the desktop app polls, the person's mode (off, ask, auto)
and the organisation's limits on it."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.core.config import get_settings
from app.db.models import Person, SourceItem
from app.db.session import get_sessionmaker
from tests.test_phase6_tasks_devices import _pair

URL = "/api/v1/devices/recordings/schedule"


async def _people(principal_id, *emails: str) -> list[uuid.UUID]:
    async with get_sessionmaker()() as db:
        people = [Person(principal_id=principal_id, emails=[e]) for e in emails]
        db.add_all(people)
        await db.commit()
        return [p.id for p in people]


async def _event(principal_id, subject, *, start, minutes=30, people=(), **extra) -> str:
    async with get_sessionmaker()() as db:
        event = SourceItem(
            principal_id=principal_id,
            source="calendar",
            external_id=f"evt-{uuid.uuid4()}",
            occurred_at=start,
            ends_at=start + timedelta(minutes=minutes) if minutes else None,
            subject=subject,
            content_hash="0" * 64,
            participant_person_ids=list(people),
            extra=extra,
        )
        db.add(event)
        await db.commit()
        return str(event.id)


async def _prefs(client, login, **body):
    return await client.patch("/api/v1/me/preferences", json=body, headers={"x-csrf-token": login})


async def _schedule(client, token):
    r = await client.get(URL, headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return r.json()


async def test_schedule_actions_follow_mode_and_policy(client, login, principal, monkeypatch):
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    inside = await _people(principal.id, "ravi@contoso.example")
    outside = await _people(principal.id, "asha@acme.com")
    sync = await _event(
        principal.id, "Weekly sync", start=now - timedelta(minutes=5), people=inside
    )
    client_call = await _event(
        principal.id, "Acme pricing", start=now + timedelta(hours=1), people=inside + outside
    )
    hr = await _event(principal.id, "HR check-in", start=now + timedelta(hours=2), people=inside)
    private = await _event(
        principal.id, "Private appointment", start=now + timedelta(hours=3), private=True
    )
    # Never listed: over, too far ahead, declined, cancelled, all-day, free.
    await _event(principal.id, "Earlier", start=now - timedelta(hours=2))
    await _event(principal.id, "Tomorrow", start=now + timedelta(hours=20))
    await _event(principal.id, "Declined", start=now, response="declined")
    await _event(principal.id, "Cancelled", start=now, is_cancelled=True)
    await _event(principal.id, "Holiday", start=now, minutes=24 * 60, is_all_day=True)
    await _event(principal.id, "Focus", start=now, show_as="free")

    # Default (auto): internal meetings record by themselves; external and private ones, and
    # calls not on the calendar, are asked about.
    body = await _schedule(client, token)
    assert body["mode"] == "auto" and body["adhoc"] == "ask"
    actions = {m["id"]: m["action"] for m in body["meetings"]}
    assert actions == {sync: "auto", client_call: "ask", hr: "auto", private: "ask"}
    by_id = {m["id"]: m for m in body["meetings"]}
    assert by_id[client_call]["external"] is True and by_id[sync]["external"] is False
    assert by_id[sync]["title"] == "Weekly sync"

    # Auto: internal meetings record by themselves; external ones and private ones still ask;
    # a personal keyword skips a meeting altogether.
    r = await _prefs(client, login, auto_record="auto", auto_record_skip=[" hr ", "", "hr"])
    assert r.status_code == 200, r.text
    assert r.json()["auto_record_skip"] == ["hr"]
    actions = {m["id"]: m["action"] for m in (await _schedule(client, token))["meetings"]}
    assert actions == {sync: "auto", client_call: "ask", hr: "skip", private: "ask"}

    # The organisation can drop the external rule, or add keywords for everyone.
    monkeypatch.setattr(get_settings(), "auto_record_external_ask", False)
    monkeypatch.setattr(get_settings(), "auto_record_skip_keywords", ["Pricing"])
    await _prefs(client, login, auto_record_skip=[])
    actions = {m["id"]: m["action"] for m in (await _schedule(client, token))["meetings"]}
    assert actions == {sync: "auto", client_call: "skip", hr: "auto", private: "ask"}

    # Off: nothing is offered at all.
    await _prefs(client, login, auto_record="off")
    body = await _schedule(client, token)
    assert body["mode"] == "off" and body["adhoc"] == "off" and body["meetings"] == []


async def test_auto_is_held_back_when_unsure(client, login, principal):
    """Unknown attendees count as external, unanswered invites are asked about, skip words
    match whole words only, and an event with no end time still counts."""
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    inside = await _people(principal.id, "ravi@contoso.example")
    async with get_sessionmaker()() as db:
        nobody = Person(principal_id=principal.id, emails=[])  # an attendee with no address
        db.add(nobody)
        await db.commit()
        unknown = nobody.id
    mystery = await _event(principal.id, "Intro call", start=now, people=inside + [unknown])
    tentative = await _event(
        principal.id, "Board prep", start=now, people=inside, response="tentativelyAccepted"
    )
    three = await _event(principal.id, "Three-way review", start=now, people=inside)
    hr = await _event(principal.id, "HR sync", start=now, people=inside)
    open_ended = await _event(
        principal.id, "Walk-in", start=now - timedelta(minutes=5), minutes=None, people=inside
    )
    await _prefs(client, login, auto_record="auto", auto_record_skip=["hr"])
    by_id = {m["id"]: m for m in (await _schedule(client, token))["meetings"]}
    assert by_id[mystery]["external"] is True and by_id[mystery]["action"] == "ask"
    assert by_id[tentative]["action"] == "ask"
    assert by_id[three]["action"] == "auto" and by_id[hr]["action"] == "skip"
    assert by_id[open_ended]["action"] == "auto"


async def test_private_events_still_honour_skip_words(client, login, principal, monkeypatch):
    _d, _k, token, _ = await _pair(client, login)
    monkeypatch.setattr(get_settings(), "auto_record_skip_keywords", ["appointment"])
    private = await _event(
        principal.id, "Private appointment", start=datetime.now(timezone.utc), private=True
    )
    body = await _schedule(client, token)
    assert [(m["id"], m["action"]) for m in body["meetings"]] == [(private, "skip")]


async def test_organisation_can_forbid_auto(client, login, principal, monkeypatch):
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    sync = await _event(principal.id, "Weekly sync", start=now)
    assert (await _prefs(client, login, auto_record="auto")).status_code == 200
    monkeypatch.setattr(get_settings(), "auto_record_allow_auto", False)
    # A choice made before the policy changed falls back to asking.
    body = await _schedule(client, token)
    assert body["mode"] == "ask"
    assert [(m["id"], m["action"]) for m in body["meetings"]] == [(sync, "ask")]
    r = await _prefs(client, login, auto_record="auto")
    assert r.status_code == 422
    prefs = (await client.get("/api/v1/me/preferences")).json()
    assert prefs["auto_record_policy"]["allow_auto"] is False
    # Settings shows (and saves back) what applies now, so saving the page still works.
    assert prefs["auto_record"] == "ask"
    assert (await _prefs(client, login, auto_record=prefs["auto_record"])).status_code == 200
    assert (await _prefs(client, login, auto_record="bogus")).status_code == 422


async def test_schedule_needs_a_device_and_recordings_on(client, login, monkeypatch):
    assert (await client.get(URL)).status_code in (401, 403)
    _d, _k, token, _ = await _pair(client, login)
    monkeypatch.setattr(get_settings(), "recordings_enabled", False)
    r = await client.get(URL, headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 409  # never 403: the desktop would sign itself out
