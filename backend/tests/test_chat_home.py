# ruff: noqa: E501
"""Chat home (2026-12-21): the brief, commitments, to-do and planner cards; answering from the
selected cards (and reusing an unchanged answer); keeping the to-do list; replies that stay in
the same email chain; Teams messages to a colleague by email."""

import json
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import respx
from anthropic.types.beta import BetaTextBlock
from sqlalchemy import delete as sa_delete
from sqlalchemy import select

from app.actions.executor import execute
from app.actions.policy import evaluate
from app.actions.tools import EmailInput, PostTeamsInput, post_teams_message, send_email
from app.agent.home import build_cards
from app.agent.home_tools import TodoIn, update_todo
from app.agent.tools.registry import ToolContext
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.connectors.base import NormalizedItem, PersonRef
from app.connectors.microsoft.graph_client import GraphClient
from app.db.models import Approval, Brief, Commitment, Intention, ItemInsight, SourceItem
from app.ingestion.service import make_pipeline
from tests.test_phase4_actions_redteam import BASE, ScriptedLLM, _policy
from tests.test_router_reports_usage import _events

CEO = "ceo@contoso.example"


@pytest.fixture(autouse=True)
async def _tidy(db, principal):
    """Other suites read some tables without filtering by person: leave no open reminder."""
    pid = principal.id
    yield
    await db.rollback()
    await db.execute(sa_delete(Intention).where(Intention.principal_id == pid))
    await db.commit()


async def _seed(db, principal):
    now = datetime.now(timezone.utc)
    today = now.date()
    pipe = make_pipeline(db, principal, None)
    me = PersonRef(CEO, "Test CEO", "to")
    await pipe.upsert(
        [
            NormalizedItem(
                source="mail",
                external_id="home-m1",
                thread_id="conv-1",
                occurred_at=now - timedelta(days=2),
                subject="Q3 budget",
                body_text="Can you confirm the Q3 budget?",
                people=[
                    PersonRef("ravi@contoso.example", "Ravi K", "from"),
                    me,
                    PersonRef("meera@contoso.example", "Meera S", "cc"),
                ],
                extra={"folder": "inbox"},
            ),
            NormalizedItem(
                source="mail",
                external_id="home-m2",
                thread_id="conv-1",
                occurred_at=now - timedelta(hours=3),
                subject="RE: Q3 budget",
                body_text="Following up on this.",
                people=[
                    PersonRef("ravi@contoso.example", "Ravi K", "from"),
                    me,
                    PersonRef("meera@contoso.example", "Meera S", "cc"),
                    PersonRef("lee@partner.example", "Lee P", "cc"),
                ],
                extra={"folder": "inbox"},
            ),
            NormalizedItem(
                source="calendar",
                external_id="home-ev1",
                occurred_at=datetime.combine(today, time(10, 0), timezone.utc),
                ends_at=datetime.combine(today, time(11, 0), timezone.utc),
                subject="Leadership sync",
                people=[PersonRef(CEO, "Test CEO", "organizer")],
                extra={"is_cancelled": False},
            ),
            NormalizedItem(
                source="calendar",
                external_id="home-ev2",
                occurred_at=datetime.combine(today, time(10, 30), timezone.utc),
                ends_at=datetime.combine(today, time(11, 30), timezone.utc),
                subject="Vendor call",
                people=[PersonRef(CEO, "Test CEO", "attendee")],
                extra={"is_cancelled": False},
            ),
        ]
    )
    await pipe.commit()
    m1, m2 = [
        await db.scalar(
            select(SourceItem).where(
                SourceItem.principal_id == principal.id, SourceItem.external_id == x
            )
        )
        for x in ("home-m1", "home-m2")
    ]
    db.add_all(
        [
            ItemInsight(
                source_item_id=m2.id,
                principal_id=principal.id,
                needs_reply=True,
                summary="Ravi wants the Q3 budget confirmed",
                score=80,
            ),
            Commitment(
                principal_id=principal.id,
                direction="i_owe",
                description="Send the board pack",
                due_date=today - timedelta(days=1),
                counterparty_name="Board",
            ),
            Commitment(
                principal_id=principal.id,
                direction="owed_to_me",
                description="Hiring plan",
                counterparty_name="Meera",
            ),
            Intention(
                principal_id=principal.id,
                kind="reminder",
                text="Call the auditor",
                origin="chat",
                due_at=now + timedelta(hours=2),
            ),
            Brief(
                principal_id=principal.id,
                brief_date=today,
                kind="daily",
                content="## Today\n- Ravi needs the Q3 budget confirmed.\n- Two meetings overlap.",
            ),
        ]
    )
    await db.commit()
    return m1, m2


async def test_home_cards_and_headline(client, login, db, principal):
    await _seed(db, principal)
    r = await client.get("/api/v1/chat/home")
    assert r.status_code == 200
    body = r.json()
    cards = {c["key"]: c for c in body["cards"]}
    assert list(cards) == ["brief", "commitments", "todo", "planner"]
    assert cards["commitments"]["count"] == 2 and cards["commitments"]["overdue"] == 1
    assert cards["todo"]["count"] == 3  # the board pack, the reminder, one email to answer
    assert cards["planner"]["count"] == 2 and cards["planner"]["clashes"] == 1
    assert "Ravi needs the Q3 budget" in cards["brief"]["preview"][0]
    assert "1 overdue commitment" in body["headline"]
    assert "1 meeting clash" in body["headline"]
    assert "1 email waiting for your reply" in body["headline"]

    text = "\n".join(c.text for c in await build_cards(db, principal))
    assert "[item " in text and "Q3 budget" in text  # an id to reply to
    assert "[overlaps the previous meeting]" in text and "overdue since" in text


async def test_selected_cards_answer_and_reuse(client, login, db, principal):
    await _seed(db, principal)
    llm = ScriptedLLM(
        [([BetaTextBlock(type="text", text="Start with the board pack.")], "end_turn")]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    ask = {"message": "What should I focus on?", "cards": ["commitments", "todo"]}
    r = await client.post("/api/v1/chat", json=ask, headers={"x-csrf-token": login})
    events = _events(r.text)
    assert ("route", {"tier": "standard", "model": "claude-opus-5-5"}) in events
    sent = llm.calls[0]["messages"][0]["content"][-1]["text"]
    assert "COMMITMENTS (open)" in sent and "TO-DO:" in sent and "PLANNER" not in sent
    assert "What should I focus on?" in sent

    # The same question about the same data, in a new conversation: no AI call.
    class Never:
        beta = SimpleNamespace(
            messages=SimpleNamespace(
                stream=lambda **kw: (_ for _ in ()).throw(AssertionError("called"))
            )
        )

    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: Never()
    r = await client.post("/api/v1/chat", json=ask, headers={"x-csrf-token": login})
    events = _events(r.text)
    assert ("route", {"tier": "local", "model": None}) in events
    assert ("text", {"text": "Start with the board pack."}) in events

    # Data changed: asked again.
    db.add(Commitment(principal_id=principal.id, direction="i_owe", description="Sign NDA"))
    await db.commit()
    llm2 = ScriptedLLM([([BetaTextBlock(type="text", text="Sign the NDA first.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm2
    r = await client.post("/api/v1/chat", json=ask, headers={"x-csrf-token": login})
    assert (
        len(llm2.calls) == 1 and "Sign NDA" in llm2.calls[0]["messages"][0]["content"][-1]["text"]
    )


async def test_words_like_brief_do_not_upgrade_selected_cards(client, login, db, principal):
    await _seed(db, principal)
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Here it is.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "Brief me and plan my day", "cards": ["brief", "planner"]},
        headers={"x-csrf-token": login},
    )
    assert ("route", {"tier": "standard", "model": "claude-opus-5-5"}) in _events(r.text)
    assert llm.calls[0]["output_config"]["effort"] != "high"


async def test_todo_tool(db, principal):
    ctx = ToolContext(db=db, principal=principal, embedder=None)
    added = await update_todo(ctx, TodoIn(action="add", text="Book flights", due_date=date.today()))
    c = await db.get(Commitment, added["todo_id"])
    assert c.direction == "i_owe" and c.origin == "manual" and c.status == "open"
    await update_todo(ctx, TodoIn(action="done", todo_id=added["todo_id"]))
    assert c.status == "done" and c.completed_at is not None
    cards = await build_cards(db, principal, ["todo"])
    assert "Book flights" not in cards[0].text


async def test_reply_goes_to_the_whole_chain(db, principal):
    m1, m2 = await _seed(db, principal)
    ctx = ToolContext(db=db, principal=principal, embedder=None, ceo_texts=["reply yes"])
    # The agent names the older email; the reply goes to the newest one in that chain, to
    # everyone on it (without the CEO).
    out = await send_email(
        ctx, EmailInput(body="Confirmed.", reply_to_id=str(m1.id), rationale="answer Ravi")
    )
    assert out["status"] == "pending_approval"
    approval = await db.get(Approval, out["approval_id"])
    assert approval.payload["reply_to_id"] == str(m2.id)
    assert approval.payload["to"] == ["ravi@contoso.example"]
    assert approval.payload["cc"] == ["meera@contoso.example", "lee@partner.example"]
    assert "same email chain" in approval.summary

    only_sender = await send_email(
        ctx,
        EmailInput(body="Yes.", reply_to_id=str(m2.id), reply_all=False, rationale="r"),
    )
    a2 = await db.get(Approval, only_sender["approval_id"])
    assert a2.payload["to"] == ["ravi@contoso.example"] and a2.payload["cc"] == []

    # Someone not on the chain: allowed if verified, with a warning on the card.
    ctx.ceo_texts.append("add sam@contoso.example")
    out = await send_email(
        ctx,
        EmailInput(
            to=["ravi@contoso.example"],
            cc=["sam@contoso.example"],
            body="Looping in Sam.",
            reply_to_id=str(m2.id),
            rationale="r",
        ),
    )
    a3 = await db.get(Approval, out["approval_id"])
    assert any("sam@contoso.example" in w and "quoted" in w for w in a3.warnings)


async def test_reply_policy_allows_people_on_the_chain(db, principal):
    _, m2 = await _seed(db, principal)
    # Lee (outside the organisation, never emailed) is on the chain being answered.
    d = await evaluate(
        db, principal, _policy(recipients=["lee@partner.example"], reply_to_item_id=m2.id)
    )
    assert d.verdict == "approve"
    d = await evaluate(db, principal, _policy(recipients=["lee@partner.example"]))
    assert d.verdict == "deny"


async def test_teams_message_to_a_colleague(db, principal):
    ctx = ToolContext(db=db, principal=principal, embedder=None)
    out = await post_teams_message(
        ctx, PostTeamsInput(to="Ravi@contoso.example", text="Running 5 late", rationale="r")
    )
    assert out["status"] == "pending_approval"
    approval = await db.get(Approval, out["approval_id"])
    assert approval.payload == {
        "to": "ravi@contoso.example",
        "text": "Running 5 late",
        "chat_id": None,
    }

    refused = await post_teams_message(
        ctx, PostTeamsInput(to="someone@elsewhere.example", text="hi", rationale="r")
    )
    assert refused["status"] == "refused"

    writes = []

    def graph(request: httpx.Request) -> httpx.Response:
        writes.append((request.url.path, json.loads(request.content or b"{}")))
        if request.url.path.endswith("/chats"):
            return httpx.Response(201, json={"id": "19:chat-1"})
        return httpx.Response(201, json={"id": "msg-1"})

    async def tok():
        return "t"

    with respx.mock(assert_all_called=False) as mock:
        mock.route(host="graph.microsoft.com").mock(side_effect=graph)
        async with GraphClient(tok, base_url=BASE) as g:
            result = await execute(db, g, principal, "post_teams_message", approval.payload)
    assert result == {"message_id": "msg-1", "chat_id": "19:chat-1"}
    create, post = writes
    assert create[1]["chatType"] == "oneOnOne"
    assert "users('ravi@contoso.example')" in create[1]["members"][1]["user@odata.bind"]
    assert post[0].endswith("/chats/19:chat-1/messages")
    assert post[1]["body"]["content"] == "Running 5 late"
