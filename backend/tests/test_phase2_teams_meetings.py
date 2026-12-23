# ruff: noqa: E501
"""Phase 2: Teams chats/channels, transcripts, call records, meetings API."""

from datetime import datetime, timedelta, timezone

import httpx
import respx
from sqlalchemy import select

from app.connectors.base import NormalizedItem, PersonRef
from app.connectors.microsoft.call_records import normalize_call
from app.connectors.microsoft.graph_client import GraphClient
from app.connectors.microsoft.transcripts import parse_vtt, render_turns
from app.db.models import Meeting, Person, SourceItem, SyncState
from app.ingestion.service import make_pipeline, run_source_sync

BASE = "https://graph.microsoft.com/v1.0"
GRAPH = "https://graph.microsoft.com"


async def _token() -> str:
    return "t"


async def _sync(db, principal, source):
    async with GraphClient(_token, base_url=BASE) as graph:
        return await run_source_sync(db, graph, principal, source, None)


VTT = """WEBVTT

0:00:01.000 --> 0:00:04.000
<v Asha Rao>Thanks for joining. Let's review the renewal.</v>

0:00:04.500 --> 0:00:07.000
<v Asha Rao>We need the revised pricing by Friday.</v>

0:00:08.000 --> 0:00:12.000
<v Test CEO>I will send the revised pricing by Thursday.</v>
"""


def test_parse_vtt_merges_speaker_turns():
    turns = parse_vtt(VTT)
    assert [(t.speaker, t.start_seconds) for t in turns] == [("Asha Rao", 1), ("Test CEO", 8)]
    assert (
        turns[0].text
        == "Thanks for joining. Let's review the renewal. We need the revised pricing by Friday."
    )
    assert (
        render_turns(turns).splitlines()[1]
        == "[00:08] Test CEO: I will send the revised pricing by Thursday."
    )


def test_normalize_call_filters_to_principal():
    rec = {
        "id": "call-1",
        "type": "peerToPeer",
        "modalities": ["audio"],
        "startDateTime": "2026-11-26T10:00:00Z",
        "endDateTime": "2026-11-26T10:12:00Z",
        "organizer": {"user": {"id": "CEO-OID", "displayName": "Test CEO"}},
        "participants": [
            {"user": {"id": "CEO-OID", "displayName": "Test CEO"}},
            {"user": {"id": "u2", "displayName": "Arjun"}},
        ],
    }
    item = normalize_call(rec, "ceo-oid")
    assert item.subject == "Call with Arjun"
    assert item.extra["duration_minutes"] == 12
    assert normalize_call(rec, "someone-else") is None


@respx.mock
async def test_teams_chat_watermark_sync(db, principal):
    me = principal.aad_object_id
    calls = {"messages": 0}

    def handler(request: httpx.Request):
        path = request.url.path
        if path == f"/v1.0/users/{me}/chats":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "19:chat1",
                            "topic": None,
                            "chatType": "oneOnOne",
                            "lastMessagePreview": {
                                "createdDateTime": datetime.now(timezone.utc).isoformat()
                            },
                            "members": [
                                {
                                    "userId": me,
                                    "displayName": "Test CEO",
                                    "email": "ceo@contoso.example",
                                },
                                {
                                    "userId": "AAD-ARJUN",
                                    "displayName": "Arjun Mehta",
                                    "email": "Arjun@contoso.example",
                                },
                            ],
                        },
                        {
                            "id": "19:stale",
                            "lastMessagePreview": {"createdDateTime": "2020-01-01T00:00:00Z"},
                            "members": [],
                        },
                    ]
                },
            )
        if path == "/v1.0/chats/19:chat1/messages":
            calls["messages"] += 1
            if calls["messages"] > 1:
                assert "lastModifiedDateTime gt" in request.url.params["$filter"]
                return httpx.Response(200, json={"value": []})
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "m2",
                            "messageType": "message",
                            "createdDateTime": "2026-11-26T09:05:00Z",
                            "lastModifiedDateTime": "2026-11-26T09:05:00Z",
                            "from": {"user": {"id": "AAD-ARJUN", "displayName": "Arjun Mehta"}},
                            "body": {
                                "contentType": "html",
                                "content": "<p>Hey <at id='0'>Priya</at>, Q3 numbers are ready.</p>",
                            },
                        },
                        {
                            "id": "sys",
                            "messageType": "systemEventMessage",
                            "createdDateTime": "2026-11-26T09:00:00Z",
                        },
                    ]
                },
            )
        if path == "/v1.0/chats/19:stale/messages":
            raise AssertionError("stale chat must not be fetched")
        return httpx.Response(404, json={"error": {"code": "unexpected"}})

    respx.route(host="graph.microsoft.com").mock(side_effect=handler)
    stats = await _sync(db, principal, "teams_chat")
    assert stats.upserted == 1
    item = await db.scalar(select(SourceItem).where(SourceItem.external_id == "19:chat1:m2"))
    assert item.subject == "Chat with Arjun Mehta"
    assert item.body_text == "Hey Priya, Q3 numbers are ready."
    arjun = await db.get(Person, item.author_person_id)
    assert arjun.aad_object_id == "aad-arjun" and arjun.emails == ["arjun@contoso.example"]
    state = await db.scalar(
        select(SyncState).where(
            SyncState.source == "teams_chat", SyncState.principal_id == principal.id
        )
    )
    assert "19:chat1" in state.backfill_checkpoint["watermarks"]

    # Second run uses the watermark and finds nothing new.
    stats = await _sync(db, principal, "teams_chat")
    assert stats.upserted == 0 and calls["messages"] == 2


@respx.mock
async def test_teams_channel_delta_with_replies(db, principal):
    db.add(
        SyncState(
            principal_id=principal.id,
            source="teams_channel",
            resource_key="team1/chan1",
            backfill_checkpoint={"team_name": "Leadership", "channel_name": "General"},
        )
    )
    await db.commit()

    def handler(request: httpx.Request):
        path = request.url.path
        if path == "/v1.0/teams/team1/members":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"userId": "u-lena", "displayName": "Lena", "email": "lena@contoso.example"}
                    ]
                },
            )
        if path == "/v1.0/teams/team1/channels/chan1/messages/delta":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "root1",
                            "messageType": "message",
                            "subject": "Platform roadmap",
                            "createdDateTime": "2026-11-25T08:00:00Z",
                            "from": {"user": {"id": "u-lena", "displayName": "Lena"}},
                            "body": {
                                "contentType": "text",
                                "content": "Roadmap draft is up for review.",
                            },
                        }
                    ],
                    "@odata.deltaLink": f"{GRAPH}/v1.0/teams/team1/channels/chan1/messages/delta?$deltatoken=d1",
                },
            )
        if path == "/v1.0/teams/team1/channels/chan1/messages/root1/replies":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "r1",
                            "messageType": "message",
                            "replyToId": "root1",
                            "createdDateTime": "2026-11-25T09:00:00Z",
                            "from": {"user": {"id": "u-lena", "displayName": "Lena"}},
                            "body": {"contentType": "text", "content": "Added the hiring section."},
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"error": {"code": "unexpected"}})

    respx.route(host="graph.microsoft.com").mock(side_effect=handler)
    stats = await _sync(db, principal, "teams_channel")
    assert stats.upserted == 2
    items = (
        await db.scalars(
            select(SourceItem).where(
                SourceItem.source == "teams_channel", SourceItem.principal_id == principal.id
            )
        )
    ).all()
    assert {i.thread_id for i in items} == {"chan1:root1"}
    assert {i.subject for i in items} == {"Platform roadmap", "Leadership › General"}
    state = await db.scalar(
        select(SyncState).where(
            SyncState.source == "teams_channel", SyncState.principal_id == principal.id
        )
    )
    assert state.delta_link.endswith("d1")


@respx.mock
async def test_transcript_sync_links_meeting(db, principal, client, login):
    now = datetime.now(timezone.utc)
    pipeline = make_pipeline(db, principal, None)
    await pipeline.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id="ev-qbr",
                occurred_at=now - timedelta(hours=2),
                ends_at=now - timedelta(hours=1),
                subject="Acme QBR",
                people=[
                    PersonRef("ceo@contoso.example", "Test CEO", "organizer"),
                    PersonRef("asha@acme.com", "Asha Rao", "attendee"),
                ],
                extra={
                    "join_url": "https://teams.microsoft.com/l/meetup-join/abc",
                    "is_cancelled": False,
                },
            )
        ]
    )
    await pipeline.commit()
    me = principal.aad_object_id

    def handler(request: httpx.Request):
        path = request.url.path
        if path == f"/v1.0/users/{me}/onlineMeetings":
            assert (
                "JoinWebUrl eq 'https://teams.microsoft.com/l/meetup-join/abc'"
                == request.url.params["$filter"]
            )
            return httpx.Response(200, json={"value": [{"id": "OM1"}]})
        if path == f"/v1.0/users/{me}/onlineMeetings/OM1/transcripts":
            return httpx.Response(
                200, json={"value": [{"id": "T1", "createdDateTime": now.isoformat()}]}
            )
        if path == f"/v1.0/users/{me}/onlineMeetings/OM1/transcripts/T1/content":
            assert request.url.params["$format"] == "text/vtt"
            return httpx.Response(200, text=VTT)
        return httpx.Response(404, json={"error": {"code": "unexpected"}})

    respx.route(host="graph.microsoft.com").mock(side_effect=handler)
    stats = await _sync(db, principal, "transcript")
    assert stats.upserted == 1
    meeting = await db.scalar(select(Meeting).where(Meeting.principal_id == principal.id))
    assert meeting.online_meeting_id == "OM1" and meeting.transcript_status == "available"
    transcript = await db.get(SourceItem, meeting.transcript_item_ids[0])
    assert transcript.subject == "Transcript: Acme QBR"
    asha = await db.scalar(
        select(Person).where(
            Person.emails.any("asha@acme.com"), Person.principal_id == principal.id
        )
    )
    assert asha.id in transcript.participant_person_ids  # speaker matched to attendee

    # Already available: not re-fetched.
    stats = await _sync(db, principal, "transcript")
    assert stats.upserted == 0

    r = await client.get("/api/v1/meetings", params={"when": "past"})
    assert r.status_code == 200
    m = r.json()["meetings"][0]
    assert m["subject"] == "Acme QBR" and m["transcript_status"] == "available"
    detail = (await client.get(f"/api/v1/meetings/{m['id']}")).json()
    assert detail["transcripts"][0]["excerpt"].startswith("[00:01] Asha Rao")


@respx.mock
async def test_transcripts_turned_off_for_tenant_backs_off(db, principal):
    from app.connectors.microsoft import transcripts as tmod

    now = datetime.now(timezone.utc)
    pipeline = make_pipeline(db, principal, None)
    await pipeline.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id=f"ev-tenant-off-{i}",
                occurred_at=now - timedelta(hours=3 + i),
                ends_at=now - timedelta(hours=2 + i),
                subject=f"Review {i}",
                people=[PersonRef("ceo@contoso.example", "Test CEO", "organizer")],
                extra={"join_url": f"https://teams.microsoft.com/l/meetup-join/{i}"},
            )
            for i in range(3)
        ]
    )
    await pipeline.commit()
    me = principal.aad_object_id
    calls: list[str] = []
    blocked = [True]

    def handler(request: httpx.Request):
        path = request.url.path
        calls.append(path)
        if path == f"/v1.0/users/{me}/onlineMeetings":
            n = request.url.params["$filter"].rstrip("'")[-1]
            return httpx.Response(200, json={"value": [{"id": f"OM{n}"}]})
        if path.endswith("/transcripts") and blocked[0]:
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": "Forbidden",
                        "message": "Graph API access to transcripts is disabled for this tenant.",
                    }
                },
            )
        if path.endswith("/transcripts"):
            return httpx.Response(200, json={"value": []})
        return httpx.Response(404, json={"error": {"code": "unexpected"}})

    respx.route(host="graph.microsoft.com").mock(side_effect=handler)
    await _sync(db, principal, "transcript")
    # One refusal stops the round: the other meetings aren't asked about.
    assert sum(p.endswith("/transcripts") for p in calls) == 1
    state = await db.scalar(
        select(SyncState).where(
            SyncState.principal_id == principal.id, SyncState.source == "transcript"
        )
    )
    assert state.last_error == tmod.TENANT_OFF
    meetings = list(await db.scalars(select(Meeting).where(Meeting.principal_id == principal.id)))
    assert all(m.transcript_status == "pending" for m in meetings)  # nothing marked as missing

    # Within the back-off window nothing is asked at all.
    calls.clear()
    await _sync(db, principal, "transcript")
    assert calls == []

    # Later, with the setting turned on, the round runs and the notice goes away.
    state.last_synced_at = now - tmod.TENANT_RECHECK - timedelta(minutes=1)
    for m in meetings:
        m.last_checked_at = None
    await db.commit()
    blocked[0] = False
    await _sync(db, principal, "transcript")
    assert sum(p.endswith("/transcripts") for p in calls) == 3
    await db.refresh(state)
    assert state.last_error is None


async def test_overlong_attendee_name_does_not_stop_calendar_sync(db, principal):
    """A calendar attendee with a 300-character name stopped a calendar syncing (2026-12-21)."""
    now = datetime.now(timezone.utc)
    pipeline = make_pipeline(db, principal, None)
    long_name = "Project steering group " + "x" * 300
    await pipeline.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id="ev-long-attendee-name",
                occurred_at=now + timedelta(hours=1),
                ends_at=now + timedelta(hours=2),
                subject="Steering group",
                people=[
                    PersonRef("steering@contoso.example", long_name, "attendee"),
                    PersonRef("x" * 330 + "@contoso.example", "Too long an address", "attendee"),
                    PersonRef("asha@acme.com", "Asha Rao", "attendee"),
                ],
            )
        ]
    )
    await pipeline.commit()
    group = await db.scalar(
        select(Person).where(
            Person.principal_id == principal.id, Person.emails.any("steering@contoso.example")
        )
    )
    assert group.display_name == long_name[:256]
    event = await db.scalar(
        select(SourceItem).where(SourceItem.external_id == "ev-long-attendee-name")
    )
    assert len(event.participant_person_ids) == 2  # the impossible address is left out
