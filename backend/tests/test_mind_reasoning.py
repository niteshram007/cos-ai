"""Situations and the rule-based reasoner (app.mind.situations, app.mind.reasoner): the mind thinks
without a model."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import (
    Approval,
    AwarenessEvent,
    Commitment,
    ItemInsight,
    Notification,
    Organization,
    Person,
    Situation,
    SourceItem,
    Task,
    Thought,
)
from app.mind import loop
from app.mind.situations import cluster
from app.taskengine import state as S

pytestmark = pytest.mark.no_microsoft

CEO_EMAIL = "ceo@contoso.example"


def person(principal, name, email, **kw):
    return Person(
        id=uuid.uuid4(), principal_id=principal.id, display_name=name, emails=[email], **kw
    )


def item(principal, source, subject, *, at, author=None, people=(), thread=None):
    return SourceItem(
        id=uuid.uuid4(),
        principal_id=principal.id,
        source=source,
        external_id=f"{source}-{uuid.uuid4()}",
        thread_id=thread,
        occurred_at=at,
        subject=subject,
        content_hash="0" * 64,
        author_person_id=author,
        participant_person_ids=list(people),
    )


async def ravi_day(db, principal, minutes=20):
    """A meeting with Ravi soon, an overdue promise to "Ravi" (no person link: resolved by name),
    and his email still waiting for a reply. The CEO is an attendee too."""
    now = datetime.now(timezone.utc)
    me = person(principal, "Test CEO", CEO_EMAIL)
    ravi = person(principal, "Ravi Kumar", "ravi@fabrikam.example")
    db.add_all([me, ravi])
    await db.flush()
    meeting = item(
        principal,
        "calendar",
        "Budget review",
        at=now + timedelta(minutes=minutes),
        people=[me.id, ravi.id],
    )
    mail = item(principal, "mail", "Q3 numbers?", at=now - timedelta(hours=1), author=ravi.id)
    db.add_all([meeting, mail])
    await db.flush()
    db.add(
        ItemInsight(
            source_item_id=mail.id,
            principal_id=principal.id,
            priority="high",
            needs_reply=True,
            score=70,
        )
    )
    promise = Commitment(
        principal_id=principal.id,
        direction="i_owe",
        description="Send Ravi the Q3 budget",
        counterparty_name="Ravi",
        due_date=date.today() - timedelta(days=2),
    )
    db.add(promise)
    await db.flush()
    return ravi, meeting, mail, promise


async def test_situation_binds_a_person_and_rules_think_without_a_model(
    db, fake_redis, principal, monkeypatch
):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    ravi, meeting, mail, promise = await ravi_day(db, principal)

    stats = await loop.pulse(db, fake_redis, None, principal)
    assert stats["noticed"] == 3 and stats["situations"] == 1
    assert stats["skipped"] == "no model configured"
    assert stats["thoughts"] == stats["by_rules"] == 2 and stats["alerts"] == 2

    events = {
        e.kind: e
        for e in await db.scalars(
            select(AwarenessEvent).where(AwarenessEvent.principal_id == principal.id)
        )
    }
    assert f"person:{ravi.id}" in events["meeting.soon"].refs
    # The commitment names only "Ravi": resolved to the one person whose name starts so.
    assert f"person:{ravi.id}" in events["commitment.overdue"].refs
    assert f"person:{ravi.id}" in events["mail.important"].refs
    # The CEO is never a reference.
    assert not any("Test CEO" in str(e.data.get("labels")) for e in events.values())

    sit = await db.scalar(select(Situation).where(Situation.principal_id == principal.id))
    assert sit.title == "Ravi Kumar" and sit.status == "open"
    assert set(sit.kinds) == {"meeting.soon", "commitment.overdue", "mail.important"}

    thoughts = {
        t.rule: t
        for t in await db.scalars(select(Thought).where(Thought.principal_id == principal.id))
    }
    assert set(thoughts) == {"meeting_owes", "meeting_mail"}
    owes = thoughts["meeting_owes"]
    assert owes.source == "rules" and owes.kind == "concern" and owes.surfaced
    assert owes.text.startswith("You meet Ravi Kumar at ")
    assert "still owe them “Send Ravi the Q3 budget”, due " in owes.text
    assert owes.confidence == pytest.approx(0.9) and owes.situation_id == sit.id
    assert "still needs a reply" in thoughts["meeting_mail"].text
    alerts = list(
        await db.scalars(
            select(Notification).where(
                Notification.principal_id == principal.id, Notification.kind == "mind"
            )
        )
    )
    assert len(alerts) == 2
    assert any(
        a.title.startswith("Before your ") and "you owe Ravi Kumar" in a.title for a in alerts
    )

    # Next pulse: same situation, nothing new to say.
    again = await loop.pulse(db, fake_redis, None, principal)
    assert again["thoughts"] == 0 and again["situations"] == 1
    assert (
        await db.scalar(select(Situation).where(Situation.principal_id == principal.id))
    ).id == sit.id

    # Settling the promise takes it out of the situation; the rest stays.
    promise.status = "done"
    await db.flush()
    await loop.pulse(db, fake_redis, None, principal)
    sit = await db.scalar(
        select(Situation).where(Situation.principal_id == principal.id, Situation.status == "open")
    )
    assert set(sit.kinds) == {"meeting.soon", "mail.important"}


async def test_unrelated_meetings_stay_apart_and_a_quiet_day_has_no_thoughts(
    db, fake_redis, principal
):
    now = datetime.now(timezone.utc)
    me = person(principal, "Test CEO", CEO_EMAIL)
    a = person(principal, "Asha Rao", "asha@fabrikam.example")
    b = person(principal, "Ben Ode", "ben@tailspin.example")
    db.add_all([me, a, b])
    await db.flush()
    db.add_all(
        [
            item(
                principal,
                "calendar",
                "1:1 Asha",
                at=now + timedelta(minutes=30),
                people=[me.id, a.id],
            ),
            item(
                principal,
                "calendar",
                "Ben intro",
                at=now + timedelta(minutes=50),
                people=[me.id, b.id],
            ),
        ]
    )
    await db.flush()
    stats = await loop.pulse(db, fake_redis, None, principal)
    # Both include the CEO, but the CEO is not a link: two situations, and no rule fires for
    # a meeting on its own.
    assert stats["situations"] == 2 and stats["thoughts"] == 0


async def test_stuck_task_and_pile_up(db, fake_redis, principal, monkeypatch):
    monkeypatch.setattr(loop, "DAY_HOURS", range(0, 24))
    now = datetime.now(timezone.utc)
    task = Task(
        principal_id=principal.id,
        title="Book the offsite venue",
        goal="Book the offsite venue",
        state=S.AWAITING_APPROVAL,
        origin="api",
        autonomy="ask",
        budget={},
        usage={},
    )
    db.add(task)
    await db.flush()
    db.add(
        Approval(
            principal_id=principal.id,
            task_id=task.id,
            tool="send_email",
            payload={},
            original_payload={},
            summary="Email the venue a deposit confirmation",
            status="pending",
            created_at=now - timedelta(hours=26),
            expires_at=now + timedelta(days=2),
        )
    )
    acme = Organization(
        principal_id=principal.id, name="Acme", domains=["acme.example"], kind="customer"
    )
    db.add(acme)
    await db.flush()
    senders = [
        person(principal, n, f"{n.lower()}@acme.example", organization_id=acme.id)
        for n in ("Ann", "Bo", "Cy")
    ]
    db.add_all(senders)
    await db.flush()
    for i, p in enumerate(senders):
        m = item(
            principal, "mail", f"Renewal question {i}", at=now - timedelta(hours=i), author=p.id
        )
        db.add(m)
        await db.flush()
        db.add(
            ItemInsight(source_item_id=m.id, principal_id=principal.id, priority="high", score=65)
        )
    await db.flush()

    stats = await loop.pulse(db, fake_redis, None, principal)
    thoughts = {
        t.rule: t
        for t in await db.scalars(select(Thought).where(Thought.principal_id == principal.id))
    }
    assert set(thoughts) == {"stuck_task", "pile_up"}
    stuck = thoughts["stuck_task"]
    assert stuck.text.startswith("“Book the offsite venue” has been stuck for 26h")
    assert stuck.surfaced  # a day or more: worth telling
    assert thoughts["pile_up"].text.startswith("3 important emails from Acme are waiting")
    assert stats["situations"] == 2


def test_cluster_is_transitive():
    def ev(i, refs, sal=50):
        return AwarenessEvent(id=i, kind="x", subject=f"e{i}", salience=sal, refs=refs, data={})

    groups = cluster(
        [
            ev(1, ["person:a"]),
            ev(2, ["person:a", "task:t"]),
            ev(3, ["task:t"], 90),
            ev(4, ["org:z"]),
        ]
    )
    assert [sorted(e.id for e in g) for g in groups] == [[1, 2, 3], [4]]
