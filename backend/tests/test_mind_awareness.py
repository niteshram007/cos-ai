"""Mind phase B, the rest: focus, goals, baselines and surprise, habituation, expectations,
learning from feedback, the "why" view, and the model as an optional voice. Everything except
the voice test runs with no model."""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent.situation import build_situation, situation_text
from app.db.models import (
    Approval,
    AwarenessEvent,
    Brief,
    Commitment,
    Device,
    Meeting,
    MindBelief,
    Notification,
    Situation,
    Task,
    Thought,
)
from app.mind import loop
from app.mind.beliefs import appraise, profile
from app.mind.expectations import expectation_ideas
from app.mind.feedback import adjustment, learn
from app.mind.focus import FOCUS_SLOTS, choose
from app.mind.goals import Goal
from app.mind.senses import Seen, record
from app.mind.situations import Bound
from app.taskengine import state as S
from tests.test_mind_reasoning import item, person, ravi_day

pytestmark = pytest.mark.no_microsoft


def overdue(principal, name, days=2):
    return Commitment(
        principal_id=principal.id,
        direction="i_owe",
        description=f"Send {name} the draft",
        counterparty_name=name,
        due_date=date.today() - timedelta(days=days),
    )


async def test_focus_holds_four_and_the_rest_waits(db, fake_redis, principal):
    names = ["Asha", "Bilal", "Chen", "Dana", "Emeka", "Farah"]
    db.add_all([overdue(principal, n) for n in names])
    await db.flush()

    stats = await loop.pulse(db, fake_redis, None, principal)
    assert stats["situations"] == 6 and stats["focus"] == FOCUS_SLOTS
    rows = list(
        await db.scalars(
            select(Situation).where(
                Situation.principal_id == principal.id, Situation.status == "open"
            )
        )
    )
    focused = [r for r in rows if r.focus_rank is not None]
    assert sorted(r.focus_rank for r in focused) == [1, 2, 3, 4]
    assert all("touches" in " ".join(r.why["reasons"]) for r in focused)  # a goal: you owe it
    assert all(r.why["urgency"] == 1.2 for r in rows)
    # Thoughts are only about what is in focus.
    thoughts = list(await db.scalars(select(Thought).where(Thought.principal_id == principal.id)))
    assert len(thoughts) == 3
    assert {t.situation_id for t in thoughts} <= {r.id for r in focused}
    assert all(t.why["by"] == "rules" and t.why["focus"] for t in thoughts)


def _bound(salience, updated, rank=None):
    row = Situation(
        id=uuid.uuid4(),
        principal_id=uuid.uuid4(),
        title=f"s{salience}",
        refs=[f"x:{salience}"],
        event_ids=[],
        kinds=[],
        salience=salience,
        status="open",
        opened_at=updated,
        updated_at=updated,
        focus_rank=rank,
    )
    return Bound(row=row, events=[])


def test_focus_novelty_incumbency_and_goals():
    now = datetime.now(timezone.utc)
    stale = [_bound(80, now - timedelta(hours=24), rank=i + 1) for i in range(4)]
    fresh = _bound(60, now)
    focus = choose([*stale, fresh], [], now)
    # 80 x 0.4 (nothing new for a day) = 0.32 < 60 x 1.0: the new situation takes a place.
    assert fresh in focus and fresh.row.focus_rank == 1
    assert sum(1 for s in stale if s.row.focus_rank is None) == 1
    assert "just changed" in fresh.row.why["reasons"]

    # An incumbent keeps its place against a slightly better newcomer (no flapping).
    a, b = _bound(60, now, rank=4), _bound(64, now)
    others = [_bound(90, now, rank=i + 1) for i in range(3)]
    choose([*others, a, b], [], now)
    assert a.row.focus_rank == 4 and b.row.focus_rank is None

    # A goal lifts a situation: x1.3.
    c, d = _bound(60, now), _bound(70, now)
    goal = Goal("commitment:1", "commitment", "Send the draft", {c.row.refs[0]})
    choose([c, d], [goal], now)
    assert c.row.why["goal"] == 1.3 and c.row.focus_rank == 1


async def test_habituation_surprise_and_goals(db, fake_redis, principal):
    now = datetime.now(timezone.utc)
    dev = f"device:{uuid.uuid4()}"
    for i in range(4):
        new = await record(
            db, principal.id, [Seen("device.offline", "Laptop", f"off:{i}", {}, [dev])], now
        )
        await appraise(db, principal, [new[0][0]], [], {}, now)
    events = list(
        await db.scalars(
            select(AwarenessEvent)
            .where(AwarenessEvent.principal_id == principal.id)
            .order_by(AwarenessEvent.id)
        )
    )
    assert [e.salience for e in events] == [20, 20, 15, 10]  # fades with each repeat
    assert "routine: seen 4 times this week (-10)" in events[-1].reasons

    # Things that need the person never fade; an approval waiting far longer than usual
    # stands out, and so does what touches a goal.
    for h in range(5):
        db.add(
            Approval(
                principal_id=principal.id,
                tool="send_mail",
                payload={},
                original_payload={},
                summary=f"old {h}",
                status="approved",
                created_at=now - timedelta(days=2, hours=h),
                decided_at=now - timedelta(days=2, hours=h) + timedelta(hours=1),
                expires_at=now,
            )
        )
    await db.flush()
    prof = await profile(db, principal, now)
    assert prof["approval_hours"]["n"] == 5 and prof["approval_hours"]["median"] == 1.0
    goal = Goal("commitment:x", "commitment", "Send Ravi the budget", {"person:ravi"})
    seen = [
        Seen(
            "approval.waiting",
            "Send the deck",
            f"aw:{i}",
            {"hours": 10},
            [f"approval:{uuid.uuid4()}", "person:ravi"],
        )
        for i in range(3)
    ]
    ids = [i for i, _, _ in await record(db, principal.id, seen, now)]
    await appraise(db, principal, ids, [goal], prof, now)
    for e in await db.scalars(select(AwarenessEvent).where(AwarenessEvent.id.in_(ids))):
        assert e.salience == 70 + 10 + 10
        assert "unusual: you usually decide within ~1h" in e.reasons
        assert "touches a goal: Send Ravi the budget" in e.reasons
        assert not any(r.startswith("routine") for r in e.reasons)


async def test_expected_but_missing(db, fake_redis, principal):
    now = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)
    # A morning brief on most days, but none today.
    for d in (1, 2, 3):
        db.add(
            Brief(
                principal_id=principal.id,
                brief_date=now.date() - timedelta(days=d),
                kind="daily",
                content="…",
                citations={},
            )
        )
    # Prep packs are made for this person; this meeting in 20 minutes has none.
    me = person(principal, "Test CEO", "ceo@contoso.example")
    ravi = person(principal, "Ravi Kumar", "ravi@fabrikam.example")
    db.add_all([me, ravi])
    await db.flush()
    earlier = item(principal, "calendar", "Earlier", at=now - timedelta(days=1), people=[me.id])
    soon = item(
        principal, "calendar", "Pricing", at=now + timedelta(minutes=20), people=[me.id, ravi.id]
    )
    db.add_all([earlier, soon])
    await db.flush()
    db.add(
        Meeting(
            principal_id=principal.id,
            calendar_item_id=earlier.id,
            transcript_status="not_online",
            prep={"summary": "…"},
            prep_generated_at=now - timedelta(days=1),
        )
    )
    # A laptop gone for two days, and a task running for three hours.
    db.add(
        Device(
            principal_id=principal.id,
            name="Work laptop",
            platform="macos",
            kind="desktop",
            public_key=uuid.uuid4().hex,
            last_seen_at=now - timedelta(days=2),
        )
    )
    db.add(
        Task(
            principal_id=principal.id,
            title="Compare vendor quotes",
            goal="Compare vendor quotes",
            state=S.RUNNING,
            origin="api",
            autonomy="auto",
            budget={},
            usage={},
            started_at=now - timedelta(hours=3),
        )
    )
    # Six important emails this hour, where one is usual.
    seen = [
        Seen("mail.important", f"m{i}", f"m:{i}", {}, [f"item:{uuid.uuid4()}"]) for i in range(6)
    ]
    await record(db, principal.id, seen, now - timedelta(minutes=10))
    await db.flush()

    prof = await profile(db, principal, now)
    assert prof["brief_days_of_7"] == 3 and prof["preps_14d"] == 1
    prof["days"] = 14
    prof["mail_per_hour"] = {"wd": [1.0] * 24, "we": [1.0] * 24}
    meeting = AwarenessEvent(
        id=999_999,
        principal_id=principal.id,
        kind="meeting.soon",
        subject="Pricing",
        data={"starts_at": soon.occurred_at.isoformat()},
        salience=50,
        reasons=[],
        dedupe_key="x",
        occurred_at=now,
        refs=[f"meeting:{soon.id}"],
    )
    sit = Bound(row=Situation(id=uuid.uuid4(), title="Pricing", why={}), events=[meeting])
    ideas = {i.rule: i for i in await expectation_ideas(db, principal, [sit], prof, now)}
    assert set(ideas) == {"no_prep", "brief_missing", "device_silent", "task_slow", "unusual_mail"}
    assert (
        ideas["no_prep"].text == "“Pricing” starts at 10:20 (in 20 min) and has no prep pack yet."
    )
    assert "usually ready by 07:30" in ideas["brief_missing"].text
    assert ideas["device_silent"].text.startswith("“Work laptop” hasn't been online for 2 days")
    assert ideas["task_slow"].text.startswith("“Compare vendor quotes” has been running for 3h")
    assert ideas["unusual_mail"].text.startswith("6 important emails arrived in the last hour")

    # With a brief written today and nothing learned yet, those two stay quiet.
    db.add(
        Brief(
            principal_id=principal.id,
            brief_date=now.date(),
            kind="daily",
            content="…",
            citations={},
        )
    )
    await db.flush()
    prof["days"] = 3
    rules = {i.rule for i in await expectation_ideas(db, principal, [sit], prof, now)}
    assert "brief_missing" not in rules and "unusual_mail" not in rules


async def test_outcomes_and_usefulness(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    now = datetime.now(timezone.utc)
    approval = Approval(
        principal_id=principal.id,
        tool="send_mail",
        payload={},
        original_payload={},
        summary="Send the deck",
        status="pending",
        created_at=now - timedelta(hours=6),
        expires_at=now + timedelta(days=1),
    )
    db.add(approval)
    await db.flush()
    ((eid, _, _),) = await record(
        db,
        principal.id,
        [
            Seen(
                "approval.waiting", "Send the deck", "aw", {"hours": 6}, [f"approval:{approval.id}"]
            )
        ],
        now - timedelta(hours=2),
    )

    def thought(rule, at, **kw):
        t = Thought(
            principal_id=principal.id,
            kind="concern",
            text=f"{rule} note",
            salience=70,
            event_ids=kw.pop("event_ids", []),
            source="rules",
            rule=rule,
            rule_key=f"{rule}:{uuid.uuid4()}",
            created_at=at,
            **kw,
        )
        db.add(t)
        return t

    acted = thought("approval_waiting", now - timedelta(hours=2), event_ids=[eid])
    opened = thought("flagged_mail", now - timedelta(hours=30), surfaced=True)
    ignored = [thought("busy", now - timedelta(hours=30 + i)) for i in range(3)]
    dismissed = thought("busy", now - timedelta(hours=1), dismissed_at=now)
    waiting = thought("pile_up", now - timedelta(hours=1))
    await db.flush()
    db.add(
        Notification(
            principal_id=principal.id,
            kind="mind",
            title="x",
            dedupe_key=f"mind:{opened.id}",
            read_at=now,
        )
    )
    approval.status, approval.decided_at = "approved", now - timedelta(minutes=30)
    await db.flush()

    table = await learn(db, principal.id, now)
    assert acted.outcome == "acted" and opened.outcome == "opened"
    assert all(t.outcome == "ignored" for t in ignored) and dismissed.outcome == "dismissed"
    assert waiting.outcome is None  # still within its day
    assert table["busy"] == {
        "acted": 0,
        "opened": 0,
        "ignored": 3,
        "dismissed": 1,
        "notes": 4,
        "score": -0.4,
    }
    stored = await db.scalar(
        select(MindBelief).where(
            MindBelief.principal_id == principal.id,
            MindBelief.kind == "rule",
            MindBelief.key == "busy",
        )
    )
    assert stored.data["score"] == -0.4
    assert adjustment(table["busy"]) == (-6, False)  # less weight, no alerts
    assert adjustment(table["approval_waiting"]) == (0, True)  # one note: still learning
    assert adjustment({"notes": 5, "score": 1.0}) == (10, True)


class VoiceLLM:
    """A model that rewords or merges the rules' notes, as told."""

    def __init__(self, decide):
        self.calls = []
        self.decide = decide
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        content = kw["messages"][0]["content"]
        found = re.search(
            r"The rules' notes this pulse \(you may reword or merge them\): (.*)\n", content
        )
        notes = json.loads(found.group(1)) if found else []
        body = json.dumps({"thoughts": [], **self.decide(notes)})
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=body)],
            stop_reason="end_turn",
            model="claude-haiku-5-5",
            usage=SimpleNamespace(
                model_dump=lambda mode=None: {"input_tokens": 1000, "output_tokens": 200}
            ),
        )


async def test_the_model_rewords_and_merges_rule_notes(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    monkeypatch.setattr(loop.get_settings(), "anthropic_api_key", "test")
    await ravi_day(db, principal)

    def decide(notes):
        assert {n["rule"] for n in notes} == {"meeting_owes", "meeting_mail"}
        return {
            # Dropping the numbers changes the facts: refused.
            "rewrites": [{"note": 1, "text": "You owe Ravi something before your meeting."}],
            "merges": [
                {
                    "notes": [1, 2],
                    "kind": "concern",
                    "text": "Before the 20-minute-away budget review: Ravi still waits for the Q3 "
                    "budget and a reply to “Q3 numbers?”.",
                    "salience": 88,
                    "alert": True,
                    "alert_title": "Two things to settle before meeting Ravi",
                }
            ],
        }

    llm = VoiceLLM(decide)
    stats = await loop.pulse(db, fake_redis, llm, principal)
    assert len(llm.calls) == 1 and "In focus now" in llm.calls[0]["messages"][0]["content"]
    assert stats["by_rules"] == 2 and stats["merged"] == 2 and stats["voiced"] == 0
    assert stats["thoughts"] == 1 and stats["alerts"] == 1
    rows = list(await db.scalars(select(Thought).where(Thought.principal_id == principal.id)))
    merged = next(t for t in rows if t.source == "model")
    parts = [t for t in rows if t.source == "rules"]
    assert all(p.outcome == "merged" and p.why["merged_into"] == str(merged.id) for p in parts)
    assert merged.surfaced and merged.salience == 88 and len(merged.why["merged"]) == 2
    alert = await db.scalar(
        select(Notification).where(
            Notification.principal_id == principal.id, Notification.kind == "mind"
        )
    )
    assert alert.title == "Two things to settle before meeting Ravi"
    # Merged notes leave the chat's awareness; the combined one and the focus are there.
    sit = await build_situation(db, fake_redis, principal.id, microsoft=False)
    assert [t["text"] for t in sit["thoughts"]] == [merged.text]
    assert sit["focus"][0]["title"] == "Ravi Kumar"
    assert "What your background mind is attending to now" in situation_text(sit)


async def test_the_model_rewording_keeps_the_facts(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    monkeypatch.setattr(loop.get_settings(), "anthropic_api_key", "test")
    await ravi_day(db, principal)
    llm = VoiceLLM(
        lambda notes: {
            "rewrites": [{"note": n["note"], "text": "Heads-up: " + n["text"]} for n in notes]
        }
    )
    stats = await loop.pulse(db, fake_redis, llm, principal)
    assert stats["voiced"] == 2 and stats["alerts"] == 2
    for t in await db.scalars(select(Thought).where(Thought.principal_id == principal.id)):
        assert t.source == "rules" and t.text == "Heads-up: " + t.why["rule_text"]
        assert t.why["voiced_by"] == "claude-haiku-5-5"
    bodies = {
        n.body
        for n in await db.scalars(
            select(Notification).where(
                Notification.principal_id == principal.id, Notification.kind == "mind"
            )
        )
    }
    assert all(b.startswith("Heads-up: ") for b in bodies)  # alerts carry the final wording


async def test_mind_api_shows_focus_goals_and_why(db, fake_redis, principal, client, login):
    # Committed, so other tests' unscoped queries must not meet these rules: an overdue
    # promise only (rule owe_overdue).
    db.add(overdue(principal, "Gita Rao"))
    await db.flush()
    await loop.pulse(db, fake_redis, None, principal)
    await db.commit()
    state = (await client.get("/api/v1/mind")).json()
    assert state["situations"][0]["focus_rank"] == 1
    assert "you owe something overdue" in state["situations"][0]["why"]["reasons"]
    assert [g["kind"] for g in state["goals"]] == ["commitment"]
    assert state["baselines"]["days"] == 0
    thought = state["thoughts"][0]
    assert thought["why"]["by"] == "rules" and thought["why"]["rule"] == "owe_overdue"
    assert thought["why"]["situation"] == "Send Gita Rao the draft"
    assert thought["outcome"] is None
    r = await client.post(
        f"/api/v1/mind/thoughts/{thought['id']}/dismiss", headers={"x-csrf-token": login}
    )
    assert r.status_code == 200
    again = (await client.get("/api/v1/mind")).json()
    assert next(t for t in again["thoughts"] if t["id"] == thought["id"])["outcome"] == "dismissed"
