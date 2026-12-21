# ruff: noqa: E501
"""Agent presence: long-term memory, live situation, tasks started from chat, proactive notices."""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock
from sqlalchemy import select

from app.agent import conversations
from app.agent.followups import report_back
from app.agent.knowledge import MAX_FACTS, add_fact, knowledge_block, list_facts
from app.agent.situation import attention_items, build_situation, situation_text
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.db.models import Approval, ConversationMessage, Device, KnowledgeFact, Task
from app.realtime.bus import mark_online
from app.taskengine import state as S
from app.taskengine.enqueue import get_task_enqueue
from app.taskengine.runner import run_task
from tests.test_phase4_actions_redteam import ScriptedLLM
from tests.test_phase6_tasks_devices import Enq, FakeLLM, done


def _use(name, tool_input, tool_id="tu_1"):
    return BetaToolUseBlock(type="tool_use", id=tool_id, name=name, input=tool_input)


def _events(text):
    out = []
    for chunk in text.strip().split("\n\n"):
        lines = chunk.split("\n")
        out.append((lines[0][7:], json.loads(lines[1][6:])))
    return out


async def _device(db, principal, name="Laptop"):
    d = Device(
        principal_id=principal.id,
        name=name,
        platform="linux",
        kind="desktop",
        public_key=uuid.uuid4().hex,
        capabilities={"computer": {"available": True}},
    )
    db.add(d)
    await db.commit()
    return d


# --- memory ----------------------------------------------------------------------------
async def test_add_fact_dedupes_and_makes_room(db, principal, monkeypatch):
    f1, created = await add_fact(db, principal.id, "  Prefers   short answers ", "preference")
    assert created and f1.content == "Prefers short answers"
    f2, created = await add_fact(db, principal.id, "prefers short answers", "preference")
    assert not created and f2.id == f1.id

    monkeypatch.setattr("app.agent.knowledge.MAX_FACTS", 2)
    await add_fact(db, principal.id, "Works with Asha on pricing", "person")
    await add_fact(db, principal.id, "Goal: close Q4 deals", "goal")
    await db.commit()
    contents = {f.content for f in await list_facts(db, principal.id)}
    assert len(contents) == 2 and "Goal: close Q4 deals" in contents
    assert MAX_FACTS == 400


async def test_knowledge_block_groups_by_category(db, principal):
    assert "Nothing yet" in knowledge_block([])
    await add_fact(db, principal.id, "Prefers mornings for deep work", "preference")
    await add_fact(db, principal.id, "Asha leads sales", "person")
    block = knowledge_block(await list_facts(db, principal.id))
    assert "Preferences:" in block and "Persons:" in block and "Asha leads sales" in block


async def test_chat_remembers_and_sees_memory_and_situation(
    client, login, db, principal, fake_redis
):
    llm = ScriptedLLM(
        [
            (
                [
                    _use(
                        "remember",
                        {"content": "Prefers bullet-point summaries", "category": "preference"},
                    )
                ],
                "tool_use",
            ),
            ([BetaTextBlock(type="text", text="Noted.")], "end_turn"),
        ]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    await _device(db, principal)
    r = await client.post(
        "/api/v1/chat", json={"message": "I like bullet points"}, headers={"x-csrf-token": login}
    )
    events = _events(r.text)
    assert ("memory", {"action": "saved", "content": "Prefers bullet-point summaries"}) in events
    fact = await db.scalar(select(KnowledgeFact).where(KnowledgeFact.principal_id == principal.id))
    assert (
        fact.category == "preference"
        and fact.source == "agent"
        and fact.conversation_id is not None
    )

    # Memory and situation travel in the user turn; the system prompt stays one stable block.
    first = llm.calls[0]
    assert len(first["system"]) == 1
    user_text = first["messages"][0]["content"][0]["text"]  # (list is shared and grows)
    assert "[Situation right now" in user_text and "Laptop (linux" in user_text
    assert "Nothing yet" in user_text  # memory was empty at the start
    assert {t["name"] for t in first["tools"]} >= {"remember", "start_task", "task_status"}
    conv_id = next(d["id"] for k, d in events if k == "conversation")

    # Same conversation, memory changed (the fact was saved): the new memory is sent once...
    llm2 = ScriptedLLM([([BetaTextBlock(type="text", text="Sure.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm2
    await client.post(
        "/api/v1/chat",
        json={"message": "Summarise my week", "conversation_id": conv_id},
        headers={"x-csrf-token": login},
    )
    newest = llm2.calls[0]["messages"][-2]["content"][0]["text"]
    assert "Prefers bullet-point summaries" in newest
    assert llm2.calls[0]["system"] == first["system"]  # unchanged prefix: thinking stays valid

    # ...and not repeated while it stays the same.
    llm3 = ScriptedLLM([([BetaTextBlock(type="text", text="Done.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm3
    await client.post(
        "/api/v1/chat",
        json={"message": "And what about next week for me?", "conversation_id": conv_id},
        headers={"x-csrf-token": login},
    )
    latest = llm3.calls[0]["messages"][-2]["content"][0]["text"]
    assert "What you know about the user" not in latest


# --- acting from conversation -------------------------------------------------------------
async def test_chat_starts_a_task_on_a_device(client, login, db, principal, fake_redis):
    device = await _device(db, principal)
    await mark_online(fake_redis, device.id)
    enq = Enq()
    client._transport.app.dependency_overrides[get_task_enqueue] = lambda: enq
    llm = ScriptedLLM(
        [
            (
                [
                    _use(
                        "start_task",
                        {
                            "goal": "Create a project plan document in Documents",
                            "title": "Project plan",
                            "device_id": str(device.id),
                        },
                    )
                ],
                "tool_use",
            ),
            ([BetaTextBlock(type="text", text="I've started it on your Laptop.")], "end_turn"),
        ]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "Draft a project plan on my laptop"},
        headers={"x-csrf-token": login},
    )
    events = _events(r.text)
    conv_id = next(d["id"] for k, d in events if k == "conversation")
    task_event = next(d for k, d in events if k == "task")
    assert task_event["title"] == "Project plan" and task_event["origin"] == "chat"

    task = await db.get(Task, uuid.UUID(task_event["id"]))
    assert str(task.origin_conversation_id) == conv_id and task.device_id == device.id
    assert enq.calls and enq.calls[0][0] == task.id
    result = json.loads(llm.calls[1]["messages"][2]["content"][0]["content"])
    assert result["status"] == "started" and result["device_online"] is True

    # Unknown device ids are refused as tool errors, not crashes.
    llm3 = ScriptedLLM(
        [
            (
                [
                    _use(
                        "start_task",
                        {"goal": "Do something useful here", "device_id": str(uuid.uuid4())},
                    )
                ],
                "tool_use",
            ),
            ([BetaTextBlock(type="text", text="That device isn't paired.")], "end_turn"),
        ]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm3
    await client.post(
        "/api/v1/chat",
        json={"message": "Start that task on my laptop again"},
        headers={"x-csrf-token": login},
    )
    err = llm3.calls[1]["messages"][2]["content"][0]
    assert err.get("is_error") and "unknown or revoked device" in err["content"]


# --- proactive follow-up -------------------------------------------------------------------
@pytest.mark.no_microsoft
async def test_finished_task_reports_back_into_its_conversation(
    db, fake_redis, principal, monkeypatch
):
    conv = await conversations.get_or_create(db, principal.id, None, "Plan the offsite")
    await db.commit()
    enq = Enq()
    from app.taskengine.service import TaskService

    task = await TaskService(db, fake_redis, enq).create(
        principal.id, goal="Plan the offsite agenda", origin="chat", origin_conversation_id=conv.id
    )
    pubsub = fake_redis.pubsub()
    await pubsub.subscribe(f"events:{principal.id}")
    await pubsub.get_message(timeout=0.1)

    assert (
        await run_task(db, fake_redis, FakeLLM([done("Agenda drafted: 3 sessions.")]), task.id, enq)
        == S.COMPLETED
    )
    notices = list(
        await db.scalars(
            select(ConversationMessage).where(ConversationMessage.conversation_id == conv.id)
        )
    )
    assert len(notices) == 1 and notices[0].visible and notices[0].meta["kind"] == "notice"
    assert "Done: Plan the offsite agenda" in notices[0].meta["text"]
    assert await conversations.load_history(db, conv.id) == []  # never replayed to the model

    msgs = []
    while (m := await pubsub.get_message(timeout=0.2)) is not None:
        if m["type"] == "message":
            msgs.append(json.loads(m["data"]))
    assert any(
        m["type"] == "conversation.notice" and m["data"]["conversation_id"] == str(conv.id)
        for m in msgs
    )


async def test_report_back_ignores_tasks_without_origin(db, fake_redis, principal):
    task = Task(principal_id=principal.id, title="x", goal="x", state=S.COMPLETED)
    db.add(task)
    await db.flush()
    await report_back(db, fake_redis, task)  # no error, nothing written


# --- situation and briefing ---------------------------------------------------------------
async def test_situation_and_attention(db, fake_redis, principal):
    device = await _device(db, principal, "Office PC")
    db.add(
        Task(
            principal_id=principal.id,
            title="Sort invoices",
            goal="g",
            state=S.AWAITING_APPROVAL,
            device_id=device.id,
        )
    )
    db.add(
        Task(
            principal_id=principal.id,
            title="Weekly report",
            goal="g",
            state=S.COMPLETED,
            result={"summary": "Sent."},
        )
    )
    db.add(
        Approval(
            principal_id=principal.id,
            tool="device_tool",
            payload={},
            original_payload={},
            summary="Delete 3 old files",
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    await db.commit()
    sit = await build_situation(db, fake_redis, principal.id, microsoft=False)
    text = situation_text(sit)
    assert "Office PC (linux" in text and "offline" in text and "Sort invoices" in text
    assert "Weekly report" in text and "Delete 3 old files" in text and "not connected" in text
    kinds = [(a["kind"], a["tone"]) for a in attention_items(sit)]
    assert (
        kinds[0] == ("approval", "warn")
        and ("task", "good") in kinds
        # No "no device is online" item since 2026-12-21: the app is used on the web.
        and not any(k == "device" for k, _ in kinds)
    )


async def test_briefing_and_memory_api(client, login, db, principal):
    h = {"x-csrf-token": login}
    b = (await client.get("/api/v1/agent/briefing")).json()
    assert b["greeting"].startswith("Good ") and "situation" in b and b["memory_count"] == 0

    r = await client.post(
        "/api/v1/agent/memory",
        json={"content": "Board meets monthly", "category": "fact", "pinned": True},
        headers=h,
    )
    assert r.status_code == 201 and r.json()["source"] == "user" and r.json()["pinned"]
    fid = r.json()["id"]
    assert (
        await client.post("/api/v1/agent/memory", json={"content": "x"}, headers=h)
    ).status_code == 422
    r = await client.patch(
        f"/api/v1/agent/memory/{fid}",
        json={"content": "Board meets on the first Monday", "pinned": False},
        headers=h,
    )
    assert r.json()["content"] == "Board meets on the first Monday" and not r.json()["pinned"]
    facts = (await client.get("/api/v1/agent/memory")).json()["facts"]
    assert [f["id"] for f in facts] == [fid]
    assert (await client.delete(f"/api/v1/agent/memory/{fid}", headers=h)).json() == {
        "status": "deleted"
    }
    assert (await client.delete(f"/api/v1/agent/memory/{fid}", headers=h)).status_code == 404
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["microsoft_connected"] is False


async def test_conversation_view_keeps_notices_separate(client, login, db, principal):
    conv = await conversations.get_or_create(db, principal.id, None, "hello")
    db.add_all(
        [
            ConversationMessage(
                conversation_id=conv.id,
                role="user",
                content=[{"type": "text", "text": "hi"}],
                visible=True,
                meta={"text": "hi"},
            ),
            ConversationMessage(
                conversation_id=conv.id,
                role="assistant",
                content=[{"type": "text", "text": "Started."}],
                visible=True,
                meta={"text": "Started."},
            ),
            ConversationMessage(
                conversation_id=conv.id,
                role="assistant",
                content=[{"type": "text", "text": "**Done: x**"}],
                visible=True,
                meta={"text": "**Done: x**", "kind": "notice", "task_id": "t1"},
            ),
        ]
    )
    await db.commit()
    msgs = (await client.get(f"/api/v1/chat/conversations/{conv.id}")).json()["messages"]
    assert [m["text"] for m in msgs] == ["hi", "Started.", "**Done: x**"]
    assert msgs[2]["kind"] == "notice" and msgs[2]["task_id"] == "t1"
