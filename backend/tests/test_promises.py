"""Awareness core phase B: promises (reminders, watches, self-checks), speaking first, autonomy."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent import conversations
from app.agent.promise_tools import MakePromiseIn, PromiseIdIn, _cancel, _make
from app.agent.situation import build_situation, situation_text
from app.agent.tools.registry import ToolInputError
from app.core.config import get_settings
from app.db.models import (
    AwarenessEvent,
    ConversationMessage,
    Intention,
    Notification,
    Task,
)
from app.mind import intentions as I
from app.mind import loop

pytestmark = pytest.mark.no_microsoft


class Enq:
    def __init__(self):
        self.calls = []

    async def __call__(self, task_id, countdown=0):
        self.calls.append((task_id, countdown))


def ctx(db, principal, conv=None):
    return SimpleNamespace(db=db, principal=principal, conversation_id=conv.id if conv else None)


async def chat(db, principal):
    conv = await conversations.get_or_create(db, principal.id, None, "Plan my week")
    await db.flush()
    return conv


async def notices(db, conv):
    return [
        m.meta["text"]
        for m in await db.scalars(
            select(ConversationMessage).where(ConversationMessage.conversation_id == conv.id)
        )
        if (m.meta or {}).get("kind") == "notice"
    ]


async def test_reminder_is_kept_once_in_its_conversation(db, fake_redis, principal):
    conv = await chat(db, principal)
    made = await _make(
        ctx(db, principal, conv),
        MakePromiseIn(tell_user="Call Ravi about the Q3 budget", in_minutes=30),
    )
    assert made["status"] == "promised" and made["kind"] == "reminder"

    sit = await build_situation(db, fake_redis, principal.id, microsoft=False)
    assert "Call Ravi" in situation_text(sit) and sit["promises"][0]["id"] == made["id"]

    now = datetime.now(timezone.utc)
    early = await loop.pulse(db, fake_redis, None, principal, now=now + timedelta(minutes=10))
    assert early["kept"] == 0
    stats = await loop.pulse(db, fake_redis, None, principal, now=now + timedelta(minutes=31))
    assert stats["kept"] == 1
    assert await notices(db, conv) == ["**Reminder:** Call Ravi about the Q3 budget"]
    note = await db.scalar(select(Notification).where(Notification.kind == "promise"))
    assert note.title.startswith("Reminder: Call Ravi") and note.link == f"/app/chat?c={conv.id}"
    i = await db.scalar(select(Intention))
    assert i.status == "done" and i.fired_at is not None
    # Never twice; and a kept notice is not replayed to the model.
    again = await loop.pulse(db, fake_redis, None, principal, now=now + timedelta(minutes=40))
    assert again["kept"] == 0 and len(await notices(db, conv)) == 1
    assert await conversations.load_history(db, conv.id) == []


async def test_watch_fires_on_a_matching_new_event(db, fake_redis, principal):
    conv = await chat(db, principal)
    await _make(
        ctx(db, principal, conv),
        MakePromiseIn(tell_user="The Acme contract is in", watch_for=["ACME", "contract"]),
    )
    db.add(Notification(principal_id=principal.id, kind="digest", title="Weekly digest"))
    await db.flush()
    assert (await loop.pulse(db, fake_redis, None, principal))["kept"] == 0  # no match

    db.add(
        Notification(principal_id=principal.id, kind="mail", title="Signed Acme contract attached")
    )
    await db.flush()
    assert (await loop.pulse(db, fake_redis, None, principal))["kept"] == 1
    text = (await notices(db, conv))[0]
    assert text.startswith("**Heads up:** The Acme contract is in")
    assert "Signed Acme contract attached" in text


async def test_watch_expires(db, fake_redis, principal):
    await _make(
        ctx(db, principal), MakePromiseIn(tell_user="Board pack arrived", watch_for=["board pack"])
    )
    later = datetime.now(timezone.utc) + timedelta(days=I.WATCH_DAYS, hours=1)
    await loop.pulse(db, fake_redis, None, principal, now=later)
    assert (await db.scalar(select(Intention))).status == "expired"


@pytest.mark.parametrize("mode", ["ask", "suggest", "auto"])
async def test_promised_work_follows_autonomy(db, fake_redis, principal, monkeypatch, mode):
    monkeypatch.setenv("MIND_AUTONOMY", mode)
    get_settings.cache_clear()
    try:
        conv = await chat(db, principal)
        await _make(
            ctx(db, principal, conv),
            MakePromiseIn(
                tell_user="Time to prepare the board update",
                in_minutes=5,
                then_do="Draft the board update from this week's notes and save it as a Word file.",
            ),
        )
        enq = Enq()
        stats = await loop.pulse(
            db,
            fake_redis,
            None,
            principal,
            now=datetime.now(timezone.utc) + timedelta(minutes=6),
            enqueue=enq,
        )
    finally:
        monkeypatch.delenv("MIND_AUTONOMY")
        get_settings.cache_clear()
    assert stats["kept"] == 1
    text = (await notices(db, conv))[0]
    task = await db.scalar(
        select(Task).where(Task.origin == "mind", Task.origin_conversation_id == conv.id)
    )
    if mode == "suggest":
        assert task is None and not enq.calls and "Want me to start on it?" in text
    else:
        assert task.autonomy == ("auto" if mode == "auto" else "ask_plan")
        assert task.origin_conversation_id == conv.id and enq.calls == [(task.id, 0)]
        assert ("approve its plan" in text) == (mode == "ask")


async def test_promise_validation_and_cancel(db, fake_redis, principal):
    c = ctx(db, principal)
    with pytest.raises(ToolInputError, match="time"):
        await _make(c, MakePromiseIn(tell_user="Nothing to anchor it"))
    with pytest.raises(ToolInputError, match="passed"):
        await _make(c, MakePromiseIn(tell_user="Yesterday", when="2020-01-01T09:00"))
    with pytest.raises(ToolInputError, match="ISO"):
        await _make(c, MakePromiseIn(tell_user="Bad time", when="tomorrow-ish"))
    made = await _make(
        c,
        MakePromiseIn(
            tell_user="Local time works",
            when=(datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
        ),
    )
    assert made["kind"] == "reminder"
    assert (await _cancel(c, PromiseIdIn(promise_id=made["id"])))["status"] == "cancelled"
    with pytest.raises(ToolInputError):
        await _cancel(c, PromiseIdIn(promise_id=made["id"]))


async def test_mind_sets_itself_a_self_check(db, fake_redis, principal):
    db.add(Notification(principal_id=principal.id, kind="mail", title="Ravi: will send figures"))
    await db.flush()

    async def create(**kw):
        ids = [int(x) for x in re.findall(r'"id": (\d+)', kw["messages"][0]["content"])]
        body = {
            "thoughts": [
                {
                    "kind": "intention",
                    "text": "See whether Ravi sent the figures.",
                    "salience": 60,
                    "event_ids": ids,
                    "alert": False,
                    "alert_title": "",
                    "check_back_minutes": 30,
                }
            ]
        }
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(body))],
            stop_reason="end_turn",
            model="claude-haiku-5-5",
            usage=SimpleNamespace(
                model_dump=lambda mode=None: {"input_tokens": 10, "output_tokens": 5}
            ),
        )

    llm = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    now = datetime.now(timezone.utc)
    await loop.pulse(db, fake_redis, llm, principal, now=now)
    check = await db.scalar(select(Intention).where(Intention.kind == "self_check"))
    assert check.origin == "mind" and check.due_at == now + timedelta(minutes=30)

    # When it comes due it is handed back to the mind as an event, never spoken directly.
    stats = await loop.pulse(db, fake_redis, None, principal, now=now + timedelta(minutes=31))
    assert stats["kept"] == 1
    due = await db.scalar(select(AwarenessEvent).where(AwarenessEvent.kind == "intention.due"))
    assert due.subject == "See whether Ravi sent the figures." and due.salience == 60
    assert await db.scalar(select(Notification).where(Notification.kind == "promise")) is None


async def test_promises_api(db, fake_redis, principal, client, login):
    made = await _make(
        ctx(db, principal), MakePromiseIn(tell_user="Renew the domain", in_minutes=60)
    )
    await db.commit()
    state = (await client.get("/api/v1/mind")).json()
    assert state["autonomy"] == "ask" and state["promises"][0]["text"] == "Renew the domain"
    r = await client.post(
        f"/api/v1/mind/promises/{made['id']}/cancel", headers={"x-csrf-token": login}
    )
    assert r.status_code == 200
    assert (await client.get("/api/v1/mind")).json()["promises"][0]["status"] == "cancelled"
