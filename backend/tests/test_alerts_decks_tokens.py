# ruff: noqa: E501
"""Live alerts, slide decks, and the token-saving rules."""

import json
import uuid
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from anthropic.types.beta import BetaTextBlock

from app.agent.router import route
from app.api.v1.chat import get_chat_llm, get_llm_client, trim_tools
from app.core.config import get_settings
from app.db.models import Device
from app.documents.generate import render
from app.documents.service import extract_text, save_upload
from app.intelligence.notify import notify
from tests.test_phase4_actions_redteam import ScriptedLLM


@pytest.fixture(autouse=True)
def docs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "docs"))


async def test_notifications_are_pushed_to_the_app_and_desktops(
    db, principal, fake_redis, monkeypatch
):
    monkeypatch.setattr("app.core.redis.get_redis", lambda: fake_redis)
    monkeypatch.setattr(fake_redis, "aclose", lambda: _noop())
    device = Device(
        principal_id=principal.id,
        name="Laptop",
        platform="linux",
        kind="desktop",
        public_key=uuid.uuid4().hex,
        status="active",
    )
    db.add(device)
    await db.commit()
    user_sub, dev_sub = fake_redis.pubsub(), fake_redis.pubsub()
    await user_sub.subscribe(f"events:{principal.id}")
    await dev_sub.subscribe(f"device:{device.id}")
    for sub in (user_sub, dev_sub):
        await sub.get_message(timeout=0.1)

    await notify(
        db,
        principal.id,
        kind="report",
        title="Morning report",
        body="3 done",
        link="/app/reports",
        dedupe_key="r1",
    )
    await notify(
        db,
        principal.id,
        kind="report",
        title="Morning report",
        body="3 done",
        link="/app/reports",
        dedupe_key="r1",
    )  # duplicate
    await db.commit()

    def drain(sub_msgs):
        return [json.loads(m["data"]) for m in sub_msgs if m and m["type"] == "message"]

    user = drain([await user_sub.get_message(timeout=0.2) for _ in range(3)])
    dev = drain([await dev_sub.get_message(timeout=0.2) for _ in range(3)])
    assert (
        len(user) == 1
        and user[0]["type"] == "notification"
        and user[0]["data"]["title"] == "Morning report"
    )
    assert len(dev) == 1 and dev[0]["type"] == "notify" and dev[0]["link"] == "/app/reports"


async def _noop():
    return None


def test_decks_render_and_read_back():
    data = render(
        "pptx",
        "Plan",
        "# Q1 Plan\n\n## Goals\n- Ship Atlas\n- 40 customers\n\n## Timeline\n- Jan: beta",
    )
    text, slides = extract_text("pptx", data)
    assert data.startswith(b"PK") and slides == 3 and "Ship Atlas" in text and "[Slide 3]" in text


async def test_full_text_preview(client, login, db, principal):
    doc = await save_upload(db, principal.id, "notes.txt", b"Line one\nLine two")
    await db.commit()
    r = (await client.get(f"/api/v1/documents/{doc.id}", params={"full": "true"})).json()
    assert r["text"] == "Line one\nLine two"
    assert "text" not in (await client.get(f"/api/v1/documents/{doc.id}")).json()


def test_more_free_answers():
    now = datetime(2026, 11, 30, 9, 41, tzinfo=ZoneInfo("Asia/Kolkata"))
    kw = {
        "first_name": "N",
        "has_attachments": False,
        "history_has_tools": False,
        "new_conversation": True,
        "now_local": now,
    }
    assert route("what time is it?", **kw).reply == "It's 09:41 (IST)."
    assert route("What's today's date", **kw).reply == "Today is Monday, 30 November 2026."
    assert route("who are you?", **kw).tier == "local"


def test_tools_offered_only_when_useful():
    tools = [
        SimpleNamespace(name=n)
        for n in (
            "remember",
            "start_task",
            "control_task",
            "search_documents",
            "read_document",
            "create_document",
        )
    ]
    none = {n.name for n in trim_tools(tools, {"devices": [], "documents": {"count": 0}}, False)}
    assert none == {"remember", "create_document"}
    full = {
        n.name
        for n in trim_tools(tools, {"devices": [{"id": "d"}], "documents": {"count": 2}}, False)
    }
    assert full == {t.name for t in tools}
    assert "read_document" in {n.name for n in trim_tools(tools, {"devices": []}, True)}


async def test_situation_is_sent_only_when_it_changes(client, login):
    llm = ScriptedLLM(
        [
            ([BetaTextBlock(type="text", text="One.")], "end_turn"),
            ([BetaTextBlock(type="text", text="Two.")], "end_turn"),
        ]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    h = {"x-csrf-token": login}
    r = await client.post(
        "/api/v1/chat", json={"message": "Anything urgent for me today?"}, headers=h
    )
    conv = json.loads(r.text.split("\n")[1][6:])["id"]
    first = llm.calls[0]["messages"][0]["content"][0]["text"]
    assert "[Situation right now" in first
    await client.post(
        "/api/v1/chat",
        json={"message": "And what should I do about it?", "conversation_id": conv},
        headers=h,
    )
    second = llm.calls[1]["messages"][-2]["content"][0]["text"]
    assert "[Situation right now" not in second and "[Current time:" in second
