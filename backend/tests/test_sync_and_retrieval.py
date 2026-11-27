# ruff: noqa: E501
"""End-to-end ingestion against a fake Graph: connectors → pipeline → Postgres → retrieval."""

import uuid
from urllib.parse import parse_qs, unquote_plus

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.connectors.microsoft.graph_client import GraphClient
from app.db.models import Chunk, Organization, Person, SourceItem, SyncState
from app.ingestion.embeddings import LocalHashEmbedder
from app.ingestion.pipeline import embed_pending_chunks
from app.ingestion.service import run_source_sync
from app.memory.queries import SearchFilters, events_between, find_people, hybrid_search

BASE = "https://graph.microsoft.com/v1.0"


def msg(
    mid,
    subject,
    body,
    sender=("Asha Rao", "asha@acme.com"),
    received="2026-11-20T08:00:00Z",
    **over,
):
    m = {
        "id": mid,
        "conversationId": f"conv-{mid}",
        "subject": subject,
        "body": {"contentType": "text", "content": body},
        "bodyPreview": body[:50],
        "from": {"emailAddress": {"name": sender[0], "address": sender[1]}},
        "toRecipients": [{"emailAddress": {"name": "Test CEO", "address": "ceo@contoso.example"}}],
        "receivedDateTime": received,
        "isRead": False,
        "isDraft": False,
        "webLink": f"https://outlook/{mid}",
    }
    m.update(over)
    return m


class FakeGraph:
    """Routes Graph requests for one user; delta responses are scripted per folder."""

    def __init__(self, oid: str) -> None:
        self.user = f"/v1.0/users/{oid}"
        self.inbox_rounds: list[list[dict]] = []
        self.sent_rounds: list[list[dict]] = [[]]
        self.calendar_rounds: list[list[dict]] = []
        self.messages: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.prefer_headers: list[str] = []

    def _delta(
        self, rounds: list[list[dict]], token: str, request: httpx.Request
    ) -> httpx.Response:
        q = parse_qs(request.url.query.decode())
        items = rounds.pop(0) if rounds else []
        if "$skiptoken" not in q and len(items) > 1:
            # Split the first response into two pages to exercise nextLink handling.
            rounds.insert(0, items[1:])
            nxt = f"https://graph.microsoft.com{request.url.path}?$skiptoken=p2"
            return httpx.Response(200, json={"value": items[:1], "@odata.nextLink": nxt})
        return httpx.Response(
            200,
            json={
                "value": items,
                "@odata.deltaLink": f"https://graph.microsoft.com{request.url.path}?$deltatoken={token}",
            },
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.prefer_headers.append(request.headers.get("prefer", ""))
        path = request.url.path
        if path == f"{self.user}/mailFolders/inbox":
            return httpx.Response(200, json={"id": "folder-inbox"})
        if path == f"{self.user}/mailFolders/sentitems":
            return httpx.Response(200, json={"id": "folder-sent"})
        if path == f"{self.user}/mailFolders/deleteditems":
            return httpx.Response(200, json={"id": "folder-deleted"})
        if path == f"{self.user}/mailFolders/inbox/messages/delta":
            return self._delta(self.inbox_rounds, "inbox", request)
        if path == f"{self.user}/mailFolders/sentitems/messages/delta":
            return self._delta(self.sent_rounds, "sent", request)
        if path == f"{self.user}/calendarView/delta":
            return self._delta(self.calendar_rounds, "cal", request)
        if path.startswith(f"{self.user}/messages/"):
            mid = path.rsplit("/", 1)[1]
            if mid in self.messages:
                return httpx.Response(200, json=self.messages[mid])
            return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
        return httpx.Response(404, json={"error": {"code": "unexpected", "message": path}})


@pytest.fixture
def embedded():
    calls: list[list[uuid.UUID]] = []

    async def enqueue(principal_id, ids):
        calls.append(ids)

    return calls, enqueue


async def _token() -> str:
    return "t"


async def _sync(db, principal, source, enqueue):
    async with GraphClient(_token, base_url=BASE) as graph:
        return await run_source_sync(db, graph, principal, source, enqueue)


@respx.mock
async def test_mail_backfill_delta_and_deletes(db, principal, embedded):
    calls, enqueue = embedded
    fake = FakeGraph(principal.aad_object_id)
    respx.route(host="graph.microsoft.com").mock(side_effect=fake)
    fake.inbox_rounds = [
        [
            msg("m1", "Q3 budget approval", "Please approve the Q3 budget by Friday."),
            msg(
                "m2",
                "Acme renewal",
                "Renewal pricing for Acme is attached.",
                sender=("Ravi", "ravi@gmail.com"),
            ),
            msg("draft", "Draft", "unsent", isDraft=True),
        ]
    ]

    stats = await _sync(db, principal, "mail", enqueue)
    assert (stats.upserted, stats.pages) == (2, 3)  # inbox: 2 pages, sentitems: 1 page
    assert any("receivedDateTime ge" in unquote_plus(str(r.url)) for r in fake.requests)
    assert all('outlook.body-content-type="text"' in p for p in fake.prefer_headers if p)

    items = (
        await db.scalars(select(SourceItem).where(SourceItem.principal_id == principal.id))
    ).all()
    assert {i.external_id for i in items} == {"m1", "m2"}
    m1 = next(i for i in items if i.external_id == "m1")
    asha = await db.get(Person, m1.author_person_id)
    assert asha.emails == ["asha@acme.com"] and asha.display_name == "Asha Rao"
    org = await db.get(Organization, asha.organization_id)
    assert org.domains == ["acme.com"]
    ravi = await db.scalar(select(Person).where(Person.emails.any("ravi@gmail.com")))
    assert ravi.organization_id is None  # free-mail domain: no organisation
    assert (
        await db.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.principal_id == principal.id)
        )
        == 2
    )
    assert sorted(len(c) for c in calls) == [1, 1]  # one embedding batch per page with changes

    states = (
        await db.scalars(select(SyncState).where(SyncState.principal_id == principal.id))
    ).all()
    assert {s.resource_key for s in states} == {"inbox", "sentitems"}
    assert all(s.delta_link and "$deltatoken" in s.delta_link for s in states)

    # Second round: m1 marked read (metadata only), m2 removed and gone, m3 new.
    chunk_ids_before = set(
        await db.scalars(select(Chunk.id).where(Chunk.principal_id == principal.id))
    )
    fake.inbox_rounds = [
        [
            msg("m1", "Q3 budget approval", "Please approve the Q3 budget by Friday.", isRead=True),
            {"id": "m2", "@removed": {"reason": "deleted"}},
            msg("m3", "Board deck", "Draft board deck for review."),
        ]
    ]
    fake.sent_rounds = [[]]
    calls.clear()
    stats = await _sync(db, principal, "mail", enqueue)
    assert (stats.upserted, stats.deleted) == (2, 1)
    db.expire_all()
    await db.refresh(principal)
    m2 = await db.scalar(select(SourceItem).where(SourceItem.external_id == "m2"))
    assert m2.is_deleted and m2.body_text is None
    m1 = await db.scalar(select(SourceItem).where(SourceItem.external_id == "m1"))
    assert m1.extra["is_read"] is True
    chunk_ids_after = set(
        await db.scalars(select(Chunk.id).where(Chunk.principal_id == principal.id))
    )
    m1_chunks = set(await db.scalars(select(Chunk.id).where(Chunk.source_item_id == m1.id)))
    assert m1_chunks <= chunk_ids_before & chunk_ids_after  # read flag did not re-chunk
    assert [len(c) for c in calls] == [1]  # only m3 needs embedding

    # Replaying the same delta page is a no-op.
    fake.inbox_rounds = [[msg("m3", "Board deck", "Draft board deck for review.")]]
    fake.sent_rounds = [[]]
    stats = await _sync(db, principal, "mail", enqueue)
    assert (stats.upserted, stats.unchanged) == (0, 1)


@respx.mock
async def test_removed_message_that_was_archived_is_kept(db, principal, embedded):
    _, enqueue = embedded
    fake = FakeGraph(principal.aad_object_id)
    respx.route(host="graph.microsoft.com").mock(side_effect=fake)
    fake.inbox_rounds = [
        [msg("keep", "Contract", "Signed contract attached.")],
        [{"id": "keep", "@removed": {}}],
    ]
    fake.sent_rounds = [[], []]
    fake.messages["keep"] = {"id": "keep", "parentFolderId": "folder-archive"}
    await _sync(db, principal, "mail", enqueue)
    stats = await _sync(db, principal, "mail", enqueue)
    assert stats.deleted == 0
    item = await db.scalar(select(SourceItem).where(SourceItem.external_id == "keep"))
    assert not item.is_deleted


@respx.mock
async def test_delta_token_expiry_restarts(db, principal, embedded):
    _, enqueue = embedded
    fake = FakeGraph(principal.aad_object_id)
    calls = {"n": 0}

    def handler(request):
        if "$deltatoken=inbox" in str(request.url) and calls["n"] == 0:
            calls["n"] += 1
            return httpx.Response(410, json={"error": {"code": "SyncStateNotFound"}})
        return fake(request)

    respx.route(host="graph.microsoft.com").mock(side_effect=handler)
    fake.inbox_rounds = [[msg("a", "First", "one")], [msg("b", "Second", "two")]]
    fake.sent_rounds = [[], []]
    await _sync(db, principal, "mail", enqueue)
    await _sync(db, principal, "mail", enqueue)
    assert calls["n"] == 1
    assert await db.scalar(select(SourceItem).where(SourceItem.external_id == "b")) is not None


def event(eid, subject, start, end, attendees=(), **over):
    e = {
        "id": eid,
        "subject": subject,
        "start": {"dateTime": start, "timeZone": "UTC"},
        "end": {"dateTime": end, "timeZone": "UTC"},
        "organizer": {"emailAddress": {"name": "Test CEO", "address": "ceo@contoso.example"}},
        "attendees": [
            {"emailAddress": {"name": n, "address": a}, "status": {"response": "accepted"}}
            for n, a in attendees
        ],
        "isCancelled": False,
    }
    e.update(over)
    return e


@respx.mock
async def test_calendar_sync_and_day_query(db, principal, embedded):
    _, enqueue = embedded
    fake = FakeGraph(principal.aad_object_id)
    respx.route(host="graph.microsoft.com").mock(side_effect=fake)
    fake.calendar_rounds = [
        [
            event(
                "e1",
                "Board prep",
                "2026-11-27T09:00:00.0000000",
                "2026-11-27T10:00:00.0000000",
                [("CFO", "cfo@contoso.example")],
            ),
            event(
                "e2",
                "Acme QBR",
                "2026-11-27T13:00:00.0000000",
                "2026-11-27T14:00:00.0000000",
                [("Asha Rao", "asha@acme.com")],
            ),
            event("e3", "Next day", "2026-11-28T09:00:00.0000000", "2026-11-28T09:30:00.0000000"),
        ]
    ]
    stats = await _sync(db, principal, "calendar", enqueue)
    assert stats.upserted == 3
    cal_request = next(r for r in fake.requests if r.url.path.endswith("calendarView/delta"))
    assert "startDateTime" in str(cal_request.url)

    from datetime import datetime, timezone

    day = datetime(2026, 11, 27, tzinfo=timezone.utc)
    events = await events_between(db, principal.id, day, day.replace(day=28))
    assert [e.subject for e in events] == ["Board prep", "Acme QBR"]

    fake.calendar_rounds = [[{"id": "e2", "@removed": {"reason": "deleted"}}]]
    stats = await _sync(db, principal, "calendar", enqueue)
    assert stats.deleted == 1
    events = await events_between(db, principal.id, day, day.replace(day=28))
    assert [e.subject for e in events] == ["Board prep"]


@respx.mock
async def test_hybrid_search_and_people(db, principal, embedded):
    calls, enqueue = embedded
    fake = FakeGraph(principal.aad_object_id)
    respx.route(host="graph.microsoft.com").mock(side_effect=fake)
    fake.inbox_rounds = [
        [
            msg(
                "s1",
                "Acme renewal pricing",
                "Acme wants a 12% discount on the renewal.",
                sender=("Asha Rao", "asha@acme.com"),
            ),
            msg(
                "s2",
                "Hiring plan",
                "We need two senior engineers for the platform team.",
                sender=("Dev Lead", "dev@contoso.example"),
            ),
            msg(
                "s3",
                "Lunch",
                "Pizza on Friday?",
                sender=("Asha Rao", "asha@acme.com"),
                received="2026-10-01T08:00:00Z",
            ),
        ]
    ]
    await _sync(db, principal, "mail", enqueue)
    embedder = LocalHashEmbedder(1024)
    for ids in calls:
        await embed_pending_chunks(db, embedder, ids)

    hits = await hybrid_search(db, principal.id, "acme renewal discount", embedder=embedder)
    assert hits[0].item.subject == "Acme renewal pricing"
    assert hits[0].item.author == "Asha Rao"
    assert "12% discount" in hits[0].snippet

    # Person filter + time filter narrow results.
    [(asha, org)] = await find_people(db, principal.id, "asha")
    assert org.name == "Acme"
    from datetime import datetime, timezone

    hits = await hybrid_search(
        db,
        principal.id,
        "",
        embedder=embedder,
        filters=SearchFilters(
            person_ids=[asha.id], since=datetime(2026, 11, 1, tzinfo=timezone.utc)
        ),
    )
    assert [h.item.subject for h in hits] == ["Acme renewal pricing"]

    # Full-text still works with no embedder.
    hits = await hybrid_search(db, principal.id, "senior engineers", embedder=None)
    assert hits[0].item.subject == "Hiring plan"

    # Scoped to the principal: another principal sees nothing.
    assert await hybrid_search(db, uuid.uuid4(), "acme", embedder=embedder) == []
