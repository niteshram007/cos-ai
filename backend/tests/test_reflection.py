"""Awareness core phases C and D: reflection (episodes, diary, lessons, recall) and presence
(server voice input, one conversation across devices)."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent import conversations
from app.agent.recall_tools import RecallIn, _recall
from app.agent.situation import situation_text
from app.db.models import (
    ConversationMessage,
    Episode,
    KnowledgeFact,
    Notification,
    Person,
    Reflection,
    SourceItem,
    Task,
    Thought,
)
from app.db.session import get_sessionmaker
from app.mind import loop, reflection
from app.taskengine import state as S

pytestmark = pytest.mark.no_microsoft

CEO_EMAIL = "ceo@contoso.example"
TODAY = datetime.now(timezone.utc).date()
YESTERDAY = TODAY - timedelta(days=1)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), timezone.utc)


def person(principal, name, email):
    return Person(id=uuid.uuid4(), principal_id=principal.id, display_name=name, emails=[email])


def meeting_item(principal, subject, when, people):
    return SourceItem(
        id=uuid.uuid4(),
        principal_id=principal.id,
        source="calendar",
        external_id=f"cal-{uuid.uuid4()}",
        occurred_at=when,
        ends_at=when + timedelta(minutes=30),
        subject=subject,
        content_hash="0" * 64,
        participant_person_ids=[p.id for p in people],
    )


async def yesterday(db, principal):
    """Yesterday: a meeting with Ravi (and the CEO), a chat with the assistant, a finished task."""
    me = person(principal, "Test CEO", CEO_EMAIL)
    ravi = person(principal, "Ravi Kumar", "ravi@fabrikam.example")
    db.add_all([me, ravi])
    await db.flush()
    meeting = meeting_item(principal, "Budget review", at(YESTERDAY, 10), [me, ravi])
    db.add(meeting)
    conv = await conversations.get_or_create(db, principal.id, None, "Plan the offsite")
    await db.flush()
    for i, (role, text) in enumerate(
        [
            ("user", "Plan the offsite for the leadership team in March"),
            ("assistant", "Here is a draft plan for a two-day offsite."),
            ("user", "No, keep it to one day please"),
        ]
    ):
        db.add(
            ConversationMessage(
                conversation_id=conv.id,
                role=role,
                content=[{"type": "text", "text": text}],
                visible=True,
                created_at=at(YESTERDAY, 14, i),
            )
        )
    task = Task(
        principal_id=principal.id,
        title="Compare venues",
        goal="Compare three offsite venues",
        state=S.COMPLETED,
        result={"summary": "Lakeside Lodge is the best value."},
        finished_at=at(YESTERDAY, 16),
    )
    db.add(task)
    await db.flush()
    return SimpleNamespace(me=me, ravi=ravi, meeting=meeting, conv=conv, task=task)


class FakeLLM:
    def __init__(self, body):
        self.calls = []
        self.body = body
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(self.body))],
            stop_reason="end_turn",
            model="claude-haiku-5-5",
            usage=SimpleNamespace(
                model_dump=lambda mode=None: {"input_tokens": 4000, "output_tokens": 600}
            ),
        )


async def test_nightly_reflection_remembers_the_day_without_a_model(db, fake_redis, principal):
    day = await yesterday(db, principal)
    now = at(TODAY, 3)
    assert await reflection.reflect_if_due(db, fake_redis, None, principal, at(TODAY, 1)) is None

    result = await reflection.reflect_if_due(db, fake_redis, None, principal, now)
    assert result["episodes"] == 3 and result["skipped"] == "no model configured"
    episodes = {
        e.kind: e
        for e in await db.scalars(select(Episode).where(Episode.principal_id == principal.id))
    }
    assert set(episodes) == {"meeting", "conversation", "task"}
    meeting = episodes["meeting"]
    assert meeting.source == f"meeting:{day.meeting.id}" and meeting.day == YESTERDAY
    assert f"person:{day.ravi.id}" in meeting.refs and f"person:{day.me.id}" not in meeting.refs
    assert meeting.people == ["Ravi Kumar"] and meeting.summary == "Budget review with Ravi Kumar."
    assert episodes["conversation"].summary.startswith("You asked: Plan the offsite")
    assert "(and 1 more message)" in episodes["conversation"].summary
    assert "Lakeside Lodge" in episodes["task"].summary

    diary = await db.scalar(select(Reflection).where(Reflection.principal_id == principal.id))
    assert diary.day == YESTERDAY and diary.complete and diary.model is None
    assert diary.summary.startswith("1 meeting, 1 conversation with me, 1 finished task")
    # Once a day.
    assert await reflection.reflect_if_due(db, fake_redis, None, principal, now) is None


async def test_reflection_with_the_model_learns_and_remembers(db, fake_redis, principal):
    await yesterday(db, principal)
    llm = FakeLLM(
        {
            "day_summary": "You reviewed the budget with Ravi and planned a one-day offsite.",
            "episodes": [
                {
                    "index": 0,
                    "title": "Budget review with Ravi",
                    "summary": "You and Ravi agreed to cut travel by 10%.",
                    "people": ["Ravi Kumar"],
                },
                {
                    "index": 1,
                    "title": "Offsite planning",
                    "summary": "You asked for a one-day leadership offsite in March.",
                    "people": ["Priya Shah"],
                },
                {"index": 9, "title": "ignored", "summary": "out of range", "people": []},
            ],
            "lessons": [
                {"kind": "about_me", "text": "Propose one-day offsites unless asked otherwise."}
            ],
            "facts": [{"category": "preference", "text": "Prefers one-day offsites"}],
        }
    )
    result = await reflection.reflect(db, fake_redis, llm, principal, YESTERDAY, at(TODAY, 3))
    assert result["model"] and result["facts"] == 1 and result["lessons"] == 1
    assert result["cost_usd"] > 0
    payload = llm.calls[0]["messages"][0]["content"]
    assert "<untrusted_content" in payload and "keep it to one day" in payload

    by_kind = {e.kind: e for e in await db.scalars(select(Episode))}
    assert by_kind["meeting"].summary == "You and Ravi agreed to cut travel by 10%."
    assert by_kind["meeting"].model == "claude-haiku-5-5"
    # A name the model found in a conversation becomes a reference for recall.
    assert "name:priya shah" in by_kind["conversation"].refs
    assert by_kind["task"].model is None  # not rewritten: keeps its plain summary
    diary = await db.scalar(select(Reflection))
    assert diary.summary.startswith("You reviewed the budget")
    assert diary.lessons[0]["text"].startswith("Propose one-day offsites")
    fact = await db.scalar(select(KnowledgeFact).where(KnowledgeFact.source == "reflect"))
    assert fact.content == "Prefers one-day offsites" and fact.category == "preference"
    # Its cost counts towards the mind's daily spend.
    assert await loop.spent_today(db, fake_redis, principal, at(TODAY, 3)) > 0

    # A later plain reflection of the same day keeps the model's richer memories.
    await reflection.reflect(db, fake_redis, None, principal, YESTERDAY, at(TODAY, 4))
    by_kind = {e.kind: e for e in await db.scalars(select(Episode))}
    assert by_kind["meeting"].summary == "You and Ravi agreed to cut travel by 10%."
    assert (await db.scalar(select(Reflection))).summary.startswith("You reviewed the budget")

    # Lessons about itself reach the chat.
    memory = await reflection.chat_memory(db, principal, at(TODAY, 9))
    assert memory["lessons"] == ["Propose one-day offsites unless asked otherwise."]


async def test_memory_comes_back_before_the_next_meeting(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    day = await yesterday(db, principal)
    await reflection.reflect(db, fake_redis, None, principal, YESTERDAY, at(TODAY, 3))
    now = datetime.now(timezone.utc)
    soon = meeting_item(
        principal, "Budget follow-up", now + timedelta(minutes=25), [day.me, day.ravi]
    )
    db.add(soon)
    await db.flush()

    await loop.pulse(db, fake_redis, None, principal, now=now)
    recall = await db.scalar(select(Thought).where(Thought.rule == "meeting_recall"))
    assert recall is not None and recall.source == "rules" and not recall.surfaced
    assert recall.text.startswith("Before “Budget follow-up” at ")
    assert "last time with Ravi Kumar" in recall.text and "“Budget review”" in recall.text
    # Once per meeting.
    await loop.pulse(db, fake_redis, None, principal, now=now + timedelta(minutes=5))
    assert len(list(await db.scalars(select(Thought).where(Thought.rule == "meeting_recall")))) == 1

    # In chat: what happened last time with the people in today's meetings.
    memory = await reflection.chat_memory(db, principal, now)
    assert memory["meeting_memories"] and "Budget review" in memory["meeting_memories"][0]
    text = situation_text(
        {
            "devices": [],
            "active_tasks": [],
            "recent_tasks": [],
            "approvals": [],
            "microsoft_connected": False,
            **memory,
        }
    )
    assert "Memory for today's upcoming meetings" in text and "Lessons from" not in text


async def test_recall_memory_tool(db, fake_redis, principal):
    await yesterday(db, principal)
    await reflection.reflect(db, fake_redis, None, principal, YESTERDAY, at(TODAY, 3))
    ctx = SimpleNamespace(db=db, principal=principal, conversation_id=None)
    found = await _recall(ctx, RecallIn(person="Ravi"))
    assert [e["title"] for e in found["episodes"]] == ["Budget review"]
    found = await _recall(ctx, RecallIn(about="offsite"))
    assert [e["kind"] for e in found["episodes"]] == ["conversation"]
    found = await _recall(ctx, RecallIn(about="Lakeside lodge"))
    assert [e["kind"] for e in found["episodes"]] == ["task"]
    assert (await _recall(ctx, RecallIn(about="zebra migration")))["episodes"] == []


async def test_dismissed_rules_get_quieter(db, fake_redis, principal, monkeypatch):
    from tests.test_mind_reasoning import ravi_day

    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    now = datetime.now(timezone.utc)
    for i in range(4):  # the person dismissed 3 of the last 4 "meeting_owes" notes
        db.add(
            Thought(
                principal_id=principal.id,
                kind="concern",
                text=f"old note {i}",
                source="rules",
                rule="meeting_owes",
                rule_key=f"meeting_owes:old{i}",
                created_at=now - timedelta(days=3, hours=i),
                dismissed_at=now - timedelta(days=3) if i < 3 else None,
            )
        )
    await db.flush()
    result = await reflection.reflect(db, fake_redis, None, principal, TODAY, now, complete=False)
    assert result["lessons"] == 1
    diary = await db.scalar(select(Reflection))
    assert diary.tuning["quiet_rules"] == {"meeting_owes": {"dismissed": 3, "of": 4}}
    assert "I'll raise those less" in diary.lessons[0]["text"] and not diary.complete

    await ravi_day(db, principal)
    await loop.pulse(db, fake_redis, None, principal)
    owes = await db.scalar(
        select(Thought).where(Thought.rule == "meeting_owes", Thought.rule_key.not_like("%old%"))
    )
    mail = await db.scalar(select(Thought).where(Thought.rule == "meeting_mail"))
    assert owes is not None and not owes.surfaced  # quieter: no alert
    assert mail.surfaced  # other rules still speak up
    alerted = await db.scalar(
        select(Notification).where(
            Notification.principal_id == principal.id,
            Notification.dedupe_key == f"mind:{owes.id}",
        )
    )
    assert alerted is None


async def test_mind_api_diary_reflect_and_forget(db, fake_redis, principal, client, login):
    await yesterday(db, principal)
    await reflection.reflect(db, fake_redis, None, principal, YESTERDAY, at(TODAY, 3))
    await db.commit()
    state = (await client.get("/api/v1/mind")).json()
    assert state["diary"][0]["day"] == YESTERDAY.isoformat() and state["reflect_hour"] == 2
    assert len(state["episodes"]) == 3
    meeting = next(e for e in state["episodes"] if e["kind"] == "meeting")

    r = await client.delete(
        f"/api/v1/mind/episodes/{meeting['id']}", headers={"x-csrf-token": login}
    )
    assert r.status_code == 200
    # Reflecting on that day again does not bring a forgotten memory back.
    async with get_sessionmaker()() as fresh:
        p = await fresh.get(type(principal), principal.id)
        await reflection.reflect(fresh, fake_redis, None, p, YESTERDAY, at(TODAY, 5))
        await fresh.commit()
    kinds = [e["kind"] for e in (await client.get("/api/v1/mind")).json()["episodes"]]
    assert sorted(kinds) == ["conversation", "task"]

    r = await client.post("/api/v1/mind/reflect", headers={"x-csrf-token": login})
    assert r.status_code == 200 and r.json()["day"] == datetime.now(timezone.utc).date().isoformat()
    again = await client.post("/api/v1/mind/reflect", headers={"x-csrf-token": login})
    assert again.status_code == 429
    other = await client.delete(
        f"/api/v1/mind/episodes/{uuid.uuid4()}", headers={"x-csrf-token": login}
    )
    assert other.status_code == 404


# --- phase D: presence ------------------------------------------------------------------------
async def test_voice_transcribe_api(client, login, fake_redis, monkeypatch):
    import app.api.v1.voice as voice_api
    from app.workers.celery_app import celery_app

    sent = []
    job = uuid.UUID("12345678123456781234567812345678")
    monkeypatch.setattr(voice_api.uuid, "uuid4", lambda: job)
    monkeypatch.setattr(celery_app, "send_task", lambda name, **kw: sent.append((name, kw)))
    await fake_redis.rpush(
        f"voice:result:{job.hex}", json.dumps({"text": "Hey, what's next?", "seconds": 1.6})
    )

    info = (await client.get("/api/v1/voice")).json()
    assert info["server_transcription"] is True
    r = await client.post(
        "/api/v1/voice/transcribe",
        files={"audio": ("clip.webm", b"\x1a\x45\xdf\xa3" + b"0" * 400, "audio/webm;codecs=opus")},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Hey, what's next?", "seconds": 1.6, "truncated": False}
    name, kw = sent[0]
    assert name == "voice.transcribe" and kw["queue"] == "voice" and kw["args"][0] == job.hex

    bad = await client.post(
        "/api/v1/voice/transcribe",
        files={"audio": ("notes.txt", b"x" * 400, "text/plain")},
        headers={"x-csrf-token": login},
    )
    assert bad.status_code == 415
    big = await client.post(
        "/api/v1/voice/transcribe",
        files={"audio": ("clip.webm", b"0" * 2_000_001, "audio/webm")},
        headers={"x-csrf-token": login},
    )
    assert big.status_code == 413


async def test_redis_waits_in_short_steps(fake_redis, monkeypatch):
    """redis-py times out reads after 5 s: no single BLPOP may block that long (voice clips and
    device tool calls wait up to minutes)."""
    from app.core.redis import blpop_wait

    blocks = []
    real = fake_redis.blpop

    async def blpop(keys, timeout=0):
        blocks.append(timeout)
        if len(blocks) == 3:
            await fake_redis.rpush(keys[0], "done")
        return await real(keys, timeout=0.01)

    monkeypatch.setattr(fake_redis, "blpop", blpop)
    got = await blpop_wait(fake_redis, "voice:result:x", 45)
    assert got[1] == "done" and len(blocks) == 3 and max(blocks) < 5


async def test_device_call_waits_in_short_steps(fake_redis, monkeypatch):
    import app.realtime.bus as bus

    device = uuid.uuid4()
    await bus.mark_online(fake_redis, device)
    blocks = []
    real = fake_redis.blpop

    async def blpop(keys, timeout=0):
        blocks.append(timeout)
        if len(blocks) == 4:  # the device answers after ~10 s
            await fake_redis.rpush(keys[0], json.dumps({"ok": True}))
        return await real(keys, timeout=0.01)

    monkeypatch.setattr(fake_redis, "blpop", blpop)
    result = await bus.call_device_tool(fake_redis, device, "screenshot", {}, timeout=120)
    assert result == {"ok": True} and max(blocks) < 5


async def test_voice_worker_answers_the_waiting_request(fake_redis, monkeypatch):
    import app.recordings.voice as voice
    import app.workers.tasks as tasks

    @asynccontextmanager
    async def redis_cm():
        yield fake_redis

    monkeypatch.setattr(tasks, "worker_redis", redis_cm)
    monkeypatch.setattr(
        voice, "transcribe_clip", lambda data: {"text": data.decode(), "seconds": 1.0}
    )
    out = await tasks._voice_transcribe("job1", "aGVsbG8=")  # "hello"
    assert "text" not in out  # spoken words never land in task results
    assert 0 < await fake_redis.ttl("voice:result:job1") <= voice.RESULT_TTL
    assert json.loads(await fake_redis.lpop("voice:result:job1"))["text"] == "hello"

    def boom(data):
        raise RuntimeError("bad audio")

    monkeypatch.setattr(voice, "transcribe_clip", boom)
    await tasks._voice_transcribe("job2", "aGVsbG8=")
    assert json.loads(await fake_redis.lpop("voice:result:job2"))["error"] == "could_not_transcribe"


def test_voice_clip_transcription_with_a_fake_engine(monkeypatch):
    import numpy as np

    import app.recordings.voice as voice
    from app.recordings.stt import Segment, set_engine

    class Engine:
        def transcribe(self, samples, rate):
            return [Segment(0, 1, "remind me"), Segment(1, 2, "at four")]

    set_engine(Engine())
    try:
        monkeypatch.setattr(
            voice, "decode_upload", lambda data, s: (np.zeros(32_000, np.float32), False)
        )
        assert voice.transcribe_clip(b"clip")["text"] == "remind me at four"
        monkeypatch.setattr(
            voice, "decode_upload", lambda data, s: (np.zeros(100, np.float32), False)
        )
        assert voice.transcribe_clip(b"clip")["text"] == ""  # too short to hold speech
    finally:
        set_engine(None)


async def test_chat_turn_is_announced_to_other_devices(client, login, db, principal, monkeypatch):
    import app.api.v1.chat as chat_api
    from tests.test_agent import FakeLLM as ChatLLM
    from tests.test_agent import _script_search_then_answer, _seed

    published = []

    async def record(redis, pid, type_, data):
        published.append((str(pid), type_, data))

    monkeypatch.setattr(chat_api, "publish_user", record)
    await _seed(db, principal)
    llm = ChatLLM(_script_search_then_answer(None))
    client._transport.app.dependency_overrides[
        chat_api.get_llm_client
    ] = client._transport.app.dependency_overrides[chat_api.get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "What does Acme want?", "client_id": "tab-1"},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 200
    conv_id = json.loads(r.text.split("data: ", 1)[1].split("\n", 1)[0])["id"]
    updates = [p for p in published if p[1] == "conversation.updated"]
    assert updates == [
        (
            str(principal.id),
            "conversation.updated",
            {"conversation_id": conv_id, "client_id": "tab-1"},
        )
    ]
