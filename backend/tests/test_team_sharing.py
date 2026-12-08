"""Master plan phase 3: sharing meeting reports with colleagues who attended, the access gate
("nobody sees a report from a meeting they weren't invited to"), and search citations that
open the cited moment of a transcript."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.auth.principals import upsert_principal
from app.auth.sessions import SessionStore
from app.db.models import AuditLog, MeetingShare, SourceItem
from app.memory.queries import app_link, transcript_moment
from tests.conftest import TEST_TENANT
from tests.test_meeting_reports import DIGEST, _series


async def _person(db, email: str, name: str):
    p = await upsert_principal(
        db,
        tenant_id=TEST_TENANT,
        aad_object_id=f"oid-{uuid.uuid4()}",
        email=email,
        display_name=name,
    )
    await db.commit()
    return p


async def _as(client, fake_redis, principal) -> str:
    """Switch `client` to a session for `principal`; returns its CSRF token."""
    sid, data = await SessionStore(fake_redis, 3600).create(principal.id)
    client.cookies.set("cos_session", sid)
    return data.csrf_token


@pytest.fixture
async def shared_meeting(db, principal):
    event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}")
    meeting.digest = {**DIGEST, "version": "test"}
    await db.commit()
    return event, meeting


async def test_share_only_with_attendees_and_recipient_view(
    client, login, fake_redis, db, principal, shared_meeting
):
    event, meeting = shared_meeting
    url = f"/api/v1/meetings/{event.id}/shares"
    owner = {"x-csrf-token": login}

    listed = (await client.get(url)).json()
    assert sorted(listed["can_share_with"]) == ["meera@contoso.example", "ravi@contoso.example"]
    # External attendee, or someone who wasn't there: refused.
    r = await client.post(url, json={"emails": ["asha@acme.com"]}, headers=owner)
    assert r.status_code == 422
    r = await client.post(url, json={"emails": ["outsider@contoso.example"]}, headers=owner)
    assert r.status_code == 422
    r = await client.post(url, json={"emails": ["Ravi@contoso.example"]}, headers=owner)
    assert r.status_code == 201 and r.json()["shared_with"] == ["ravi@contoso.example"]
    share_id = r.json()["shares"][0]["id"]

    ravi = await _person(db, "ravi@contoso.example", "Ravi Kumar")
    outsider = await _person(db, "outsider@contoso.example", "Not Invited")

    await _as(client, fake_redis, ravi)
    mine = {s["id"]: s for s in (await client.get("/api/v1/shared")).json()["shared"]}
    assert share_id in mine and mine[share_id]["owner"] == "Test CEO"  # other tests share too
    report = (await client.get(f"/api/v1/shared/{share_id}")).json()
    assert report["digest"]["summary"] == DIGEST["summary"]
    assert "follow_up_email" not in report["digest"]  # the owner's draft stays private
    assert report["transcripts"] == []  # not included unless chosen
    # The grantee still can't open the owner's own meeting, prep, recordings or audio.
    assert (await client.get(f"/api/v1/meetings/{event.id}")).status_code == 404
    assert (await client.get(f"/api/v1/meetings/{event.id}/shares")).status_code == 404

    # Someone who wasn't invited sees nothing, even with the share id.
    await _as(client, fake_redis, outsider)
    assert (await client.get("/api/v1/shared")).json()["shared"] == []
    assert (await client.get(f"/api/v1/shared/{share_id}")).status_code == 404

    # Owner includes the transcript, then revokes.
    await _as(client, fake_redis, principal)
    owner = {"x-csrf-token": await _as(client, fake_redis, principal)}
    r = await client.post(
        url, json={"emails": ["ravi@contoso.example"], "include_transcript": True}, headers=owner
    )
    assert r.status_code == 201
    await _as(client, fake_redis, ravi)
    report = (await client.get(f"/api/v1/shared/{share_id}")).json()
    assert "Q1 plan" in report["transcripts"][0]["text"]

    owner = {"x-csrf-token": await _as(client, fake_redis, principal)}
    assert (await client.delete(f"{url}/{share_id}", headers=owner)).status_code == 200
    await _as(client, fake_redis, ravi)
    assert (await client.get(f"/api/v1/shared/{share_id}")).status_code == 404
    assert share_id not in {s["id"] for s in (await client.get("/api/v1/shared")).json()["shared"]}

    actions = {
        a.action
        for a in await db.scalars(select(AuditLog).where(AuditLog.target == str(meeting.id)))
    }
    assert {"meeting.shared", "meeting.share_viewed", "meeting.share_revoked"} <= actions


async def test_share_requires_owner_and_csrf(client, login, fake_redis, db, shared_meeting):
    event, _meeting = shared_meeting
    url = f"/api/v1/meetings/{event.id}/shares"
    assert (await client.post(url, json={})).status_code == 403  # no CSRF header
    r = await client.post(url, json={}, headers={"x-csrf-token": login})
    assert r.status_code == 201
    assert sorted(r.json()["shared_with"]) == ["meera@contoso.example", "ravi@contoso.example"]
    share_id = r.json()["shares"][0]["id"]
    # Another user can't share or revoke someone else's meeting.
    ravi = await _person(db, "ravi@contoso.example", "Ravi Kumar")
    csrf = await _as(client, fake_redis, ravi)
    assert (await client.post(url, json={}, headers={"x-csrf-token": csrf})).status_code == 404
    assert (
        await client.delete(f"{url}/{share_id}", headers={"x-csrf-token": csrf})
    ).status_code == 404
    assert (await db.get(MeetingShare, uuid.UUID(share_id))).revoked_at is None


async def test_deleting_the_meeting_removes_shares(db, principal, shared_meeting, client, login):
    event, meeting = shared_meeting
    r = await client.post(
        f"/api/v1/meetings/{event.id}/shares", json={}, headers={"x-csrf-token": login}
    )
    assert r.status_code == 201
    await db.delete(await db.get(SourceItem, event.id))  # the event goes; meeting + shares cascade
    await db.commit()
    assert not list(
        await db.scalars(select(MeetingShare).where(MeetingShare.meeting_id == meeting.id))
    )


def test_citation_links_open_the_moment():
    event_id = uuid.uuid4()
    assert transcript_moment("[12:30] Ravi Kumar: On hiring...") == 750
    assert transcript_moment("…[1:02:03] Asha: yes") == 3723
    assert transcript_moment("no timestamps here") is None
    extra = {"calendar_item_id": str(event_id)}
    assert (
        app_link("transcript", uuid.uuid4(), extra, "x [12:30] Ravi: y")
        == f"/app/meetings/{event_id}#t=750"
    )
    assert app_link("transcript", uuid.uuid4(), extra) == f"/app/meetings/{event_id}"
    assert app_link("adhoc_meeting", event_id, {}) == f"/app/meetings/{event_id}"
    assert app_link("mail", uuid.uuid4(), {}) is None


async def test_search_results_carry_app_links(client, login, db, principal, shared_meeting):
    event, meeting = shared_meeting
    # Real transcripts (Teams and recordings) record their calendar event, as ingestion does.
    transcript = await db.get(SourceItem, meeting.transcript_item_ids[0])
    transcript.extra = {**transcript.extra, "calendar_item_id": str(event.id)}
    await db.commit()
    r = await client.get("/api/v1/search", params={"q": "hiring"})
    assert r.status_code == 200, r.text
    hits = [h for h in r.json()["results"] if h["id"] == str(transcript.id)]
    assert hits and hits[0]["app_link"].startswith(f"/app/meetings/{event.id}")


async def test_reshare_never_changes_existing_or_revoked_shares(
    client, login, fake_redis, db, principal, shared_meeting
):
    event, meeting = shared_meeting
    url = f"/api/v1/meetings/{event.id}/shares"
    h = {"x-csrf-token": login}
    r = await client.post(url, json={"emails": ["ravi@contoso.example"]}, headers=h)
    ravi_share = r.json()["shares"][0]["id"]
    # "Share with everyone" with the transcript box ticked: adds Meera, leaves Ravi untouched.
    r = await client.post(url, json={"include_transcript": True}, headers=h)
    assert r.json()["shared_with"] == ["meera@contoso.example"]
    rows = {
        x.grantee_email: x
        for x in await db.scalars(select(MeetingShare).where(MeetingShare.meeting_id == meeting.id))
    }
    assert rows["ravi@contoso.example"].include_transcript is False
    assert rows["meera@contoso.example"].include_transcript is True
    # A share the owner stopped stays stopped on "share with everyone"...
    await client.delete(f"{url}/{ravi_share}", headers=h)
    r = await client.post(url, json={}, headers=h)
    assert r.status_code == 201 and r.json()["shared_with"] == []
    await db.refresh(rows["ravi@contoso.example"])
    assert rows["ravi@contoso.example"].revoked_at is not None
    # ...and only an explicit choice restores it.
    r = await client.post(url, json={"emails": ["ravi@contoso.example"]}, headers=h)
    await db.refresh(rows["ravi@contoso.example"])
    assert rows["ravi@contoso.example"].revoked_at is None


async def test_removed_attendee_loses_access(
    client, login, fake_redis, db, principal, shared_meeting
):
    event, _meeting = shared_meeting
    r = await client.post(
        f"/api/v1/meetings/{event.id}/shares",
        json={"emails": ["ravi@contoso.example"]},
        headers={"x-csrf-token": login},
    )
    share_id = r.json()["shares"][0]["id"]
    ravi = await _person(db, "ravi@contoso.example", "Ravi Kumar")
    await _as(client, fake_redis, ravi)
    assert (await client.get(f"/api/v1/shared/{share_id}")).status_code == 200
    # Ravi is taken off the meeting (calendar update): the share no longer opens.
    from app.db.models import Person

    ravi_person = await db.scalar(
        select(Person).where(
            Person.principal_id == principal.id, Person.emails.any("ravi@contoso.example")
        )
    )
    ev = await db.get(SourceItem, event.id)
    ev.participant_person_ids = [p for p in ev.participant_person_ids if p != ravi_person.id]
    await db.commit()
    assert (await client.get(f"/api/v1/shared/{share_id}")).status_code == 404
    assert share_id not in {s["id"] for s in (await client.get("/api/v1/shared")).json()["shared"]}
