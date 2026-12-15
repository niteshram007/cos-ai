"""Awareness core (app.mind): senses, attention, the thought loop, its budget, and the API."""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent.situation import build_situation, situation_text
from app.db.models import AwarenessEvent, Commitment, Device, Notification, Task, Thought
from app.mind import loop
from app.mind.attention import score
from app.mind.senses import record, sense
from app.taskengine import state as S

pytestmark = pytest.mark.no_microsoft


class FakeLLM:
    """`beta.messages.create` returning one scripted structured response per call."""

    def __init__(self, thoughts_for=None):
        self.calls = []
        self.thoughts_for = thoughts_for or (lambda ids: [])
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        payload = kw["messages"][0]["content"]
        ids = [int(x) for x in re.findall(r'"id": (\d+)', payload)]
        body = json.dumps({"thoughts": self.thoughts_for(ids)})
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=body)],
            stop_reason="end_turn",
            model="claude-haiku-5-5",
            usage=SimpleNamespace(
                model_dump=lambda mode=None: {"input_tokens": 1000, "output_tokens": 200}
            ),
        )


def concern(ids, alert=True):
    return [
        {
            "kind": "concern",
            "text": "The offsite task failed and you owe Ravi the budget, overdue since yesterday.",
            "salience": 80,
            "event_ids": ids,
            "alert": alert,
            "alert_title": "Two things are slipping",
            "check_back_minutes": 0,
        }
    ]


async def failed_task_and_overdue(db, principal):
    task = Task(
        principal_id=principal.id,
        title="Plan the offsite",
        goal="Plan the offsite",
        state=S.FAILED,
        origin="api",
        autonomy="auto",
        error="calendar unavailable",
        budget={},
        usage={},
    )
    db.add(task)
    db.add(
        Commitment(
            principal_id=principal.id,
            direction="i_owe",
            description="Send Ravi the Q3 budget",
            counterparty_name="Ravi",
            due_date=date.today() - timedelta(days=1),
        )
    )
    db.add(Notification(principal_id=principal.id, kind="digest", title="Weekly digest is ready"))
    await db.flush()
    return task


def test_attention_rules():
    assert score("task.failed", {})[0] == 70
    owed, reasons = score("commitment.overdue", {"direction": "i_owe"})
    assert owed == 70 and "the user owes this" in reasons
    assert score("commitment.overdue", {"direction": "owed_to_me"})[0] == 55
    assert score("meeting.soon", {"minutes": 10})[0] == 70
    mail, why = score("mail.important", {"score": 50, "needs_reply": True, "priority": "high"})
    assert mail == 70 and "needs a reply" in why
    assert score("device.online", {})[0] < 40  # noticed, never thought about


async def test_pulse_notices_thinks_and_alerts_once(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    await failed_task_and_overdue(db, principal)
    llm = FakeLLM(lambda ids: concern(ids))

    stats = await loop.pulse(db, fake_redis, llm, principal)
    # The rules note the failure and the overdue promise; the model adds the one thought left.
    assert stats == {
        "noticed": 3,
        "kept": 0,
        "situations": 3,
        "focus": 3,
        "thoughts": 3,
        "by_rules": 2,
        "voiced": 0,
        "merged": 0,
        "alerts": 1,
        "skipped": None,
    }
    assert len(llm.calls) == 1
    call = llm.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["output_config"]["effort"] == "low"
    assert "<untrusted_content" in call["messages"][0]["content"]
    assert "Write at most 1 thought(s)" in call["messages"][0]["content"]
    assert '"by": "rules"' in call["messages"][0]["content"]
    rules = {
        t.rule: t
        for t in await db.scalars(
            select(Thought).where(Thought.principal_id == principal.id, Thought.source == "rules")
        )
    }
    assert set(rules) == {"task_failed", "owe_overdue"}
    assert rules["task_failed"].text == "“Plan the offsite” failed: calendar unavailable."
    assert rules["owe_overdue"].text.startswith("You owe Ravi “Send Ravi the Q3 budget”")
    assert all(t.cost_usd == 0 and t.model is None for t in rules.values())

    events = list(
        await db.scalars(
            select(AwarenessEvent)
            .where(AwarenessEvent.principal_id == principal.id)
            .order_by(AwarenessEvent.id)
        )
    )
    kinds = {e.kind: e for e in events}
    assert set(kinds) == {"task.failed", "commitment.overdue", "notice.digest"}
    assert all(e.appraised_at is not None for e in events)
    thought = await db.scalar(
        select(Thought).where(Thought.principal_id == principal.id, Thought.source == "model")
    )
    assert thought.surfaced and thought.kind == "concern"
    assert set(thought.event_ids) <= {e.id for e in events}
    # 1000 in + 200 out on Haiku: (1000 x $0.10 + 200 x $0.50) / 1M
    assert thought.cost_usd == pytest.approx(0.0002)
    alert = await db.scalar(
        select(Notification).where(
            Notification.principal_id == principal.id, Notification.kind == "mind"
        )
    )
    assert alert.title == "Two things are slipping" and alert.link == "/app/mind"

    # The next pulse sees the same things again: nothing new, no model call.
    again = await loop.pulse(db, fake_redis, llm, principal)
    assert again["noticed"] == 0 and again["thoughts"] == 0 and len(llm.calls) == 1

    # The thought is part of the chat agent's awareness.
    sit = await build_situation(db, fake_redis, principal.id, microsoft=False)
    assert sit["thoughts"][0]["text"].startswith("The offsite task failed")
    assert "background notes" in situation_text(sit)


async def test_no_alert_at_night_or_over_the_daily_limit(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0))  # it is "night"
    await failed_task_and_overdue(db, principal)
    stats = await loop.pulse(db, fake_redis, FakeLLM(lambda ids: concern(ids)), principal)
    assert stats["thoughts"] == 3 and stats["alerts"] == 0
    assert (
        await db.scalar(
            select(Notification).where(
                Notification.principal_id == principal.id, Notification.kind == "mind"
            )
        )
        is None
    )


async def test_budget_and_missing_model_leave_events_pending(db, fake_redis, principal):
    await failed_task_and_overdue(db, principal)
    now = datetime.now(timezone.utc)
    await fake_redis.set(f"mind:spend:{principal.id}:{now.strftime('%Y%m%d')}", "5")
    llm = FakeLLM(lambda ids: concern(ids))
    stats = await loop.pulse(db, fake_redis, llm, principal)
    assert stats["skipped"] == "daily budget reached" and not llm.calls
    assert stats["by_rules"] == 2  # the rules think on without the model
    pending = list(
        await db.scalars(
            select(AwarenessEvent).where(
                AwarenessEvent.principal_id == principal.id, AwarenessEvent.appraised_at.is_(None)
            )
        )
    )
    assert {e.kind for e in pending} == {"task.failed", "commitment.overdue", "notice.digest"}

    await fake_redis.delete(f"mind:spend:{principal.id}:{now.strftime('%Y%m%d')}")
    stats = await loop.pulse(db, fake_redis, None, principal)
    assert stats["skipped"] == "no model configured"
    assert stats["thoughts"] == 0  # the rules' ideas are not repeated within a day


async def test_quiet_events_are_noticed_without_a_thought(db, fake_redis, principal):
    db.add(
        Notification(principal_id=principal.id, kind="task_completed", title="covered elsewhere")
    )
    task = Task(
        principal_id=principal.id,
        title="Tidy the inbox",
        goal="Tidy the inbox",
        state=S.RUNNING,
        origin="api",
        autonomy="auto",
        budget={},
        usage={},
    )
    db.add(task)
    await db.flush()
    llm = FakeLLM(lambda ids: concern(ids))
    stats = await loop.pulse(db, fake_redis, llm, principal)
    assert stats["noticed"] == 1 and stats["thoughts"] == 0 and not llm.calls
    event = await db.scalar(
        select(AwarenessEvent).where(AwarenessEvent.principal_id == principal.id)
    )
    assert event.kind == "task.started" and event.appraised_at is not None


async def test_device_presence_baseline_then_changes(db, fake_redis, principal):
    device = Device(
        principal_id=principal.id,
        name="Laptop",
        platform="linux",
        kind="desktop",
        public_key="k" * 44,
        status="active",
    )
    db.add(device)
    await db.flush()
    assert await sense(db, fake_redis, principal) == []  # first look: baseline only
    await fake_redis.set(f"presence:{device.id}", "1")
    seen = await sense(db, fake_redis, principal)
    assert [s.kind for s in seen] == ["device.online"]
    assert len(await record(db, principal.id, seen)) == 1
    assert await record(db, principal.id, seen) == []  # deduplicated


async def test_mind_api(db, fake_redis, principal, client, login, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0))
    await failed_task_and_overdue(db, principal)
    await loop.pulse(db, fake_redis, FakeLLM(lambda ids: concern(ids, alert=False)), principal)
    await db.commit()

    state = (await client.get("/api/v1/mind")).json()
    assert state["enabled"] and len(state["thoughts"]) == 3 and len(state["events"]) == 3
    assert {t["source"] for t in state["thoughts"]} == {"rules", "model"}
    assert len(state["situations"]) == 3
    assert state["spent_today_usd"] == pytest.approx(0.0002, abs=1e-4)
    for t in state["thoughts"]:
        r = await client.post(
            f"/api/v1/mind/thoughts/{t['id']}/dismiss", headers={"x-csrf-token": login}
        )
        assert r.status_code == 200
    assert all(t["dismissed"] for t in (await client.get("/api/v1/mind")).json()["thoughts"])
    missing = await client.post(
        f"/api/v1/mind/thoughts/{uuid.uuid4()}/dismiss", headers={"x-csrf-token": login}
    )
    assert missing.status_code == 404
    # A dismissed thought leaves the chat's awareness.
    sit = await build_situation(db, fake_redis, principal.id, microsoft=False)
    assert sit["thoughts"] == []

    # "Think now" runs a pulse (no model key in tests: noticing only), at most once a minute.
    first = await client.post("/api/v1/mind/pulse", headers={"x-csrf-token": login})
    assert first.status_code == 200 and first.json()["noticed"] == 0
    second = await client.post("/api/v1/mind/pulse", headers={"x-csrf-token": login})
    assert second.status_code == 429
