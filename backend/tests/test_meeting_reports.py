"""Master plan phase 2: richer reports (chapters, key questions), recurring-meeting recap in
the prep pack, and the recap email queued for approval to internal attendees only."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.connectors.base import NormalizedItem, PersonRef
from app.db.models import Approval, Commitment, Meeting, SourceItem
from app.ingestion.service import make_pipeline
from app.intelligence.meetings import (
    build_prep_context,
    generate_digest,
    generate_prep,
    previous_in_series,
)
from tests.test_phase3_intelligence import FakeLLM

DIGEST = {
    "summary": "Agreed the Q1 plan; hiring decision next week.",
    "decisions": [{"description": "Ship Q1 plan as drafted", "decided_by": "Test CEO"}],
    "action_items": [
        {
            "owner_name": "Ravi Kumar",
            "owner_is_ceo": False,
            "description": "Send hiring plan",
            "due_date": None,
        }
    ],
    "open_questions": ["Do we need a second designer?"],
    "follow_up_email": {"subject": "Weekly sync recap", "body": "Thanks all. Decisions: ..."},
    "chapters": [{"start": "00:00", "title": "Q1 plan"}, {"start": "12:30", "title": "Hiring"}],
    "key_questions": [
        {"question": "Is the budget approved?", "answered": True, "answer": "Yes, last Friday."},
        {"question": "Second designer?", "answered": False, "answer": None},
    ],
}


async def _series(db, principal, *, series="series-1", weeks_ago=1, ext=None):
    """One occurrence of a weekly series with a transcript, attendees inside and outside."""
    now = datetime.now(timezone.utc)
    ext = ext or f"{series}-{weeks_ago}-{uuid.uuid4().hex[:6]}"
    pipe = make_pipeline(db, principal, None)
    people = [
        PersonRef("ceo@contoso.example", "Test CEO", "organizer"),
        PersonRef("ravi@contoso.example", "Ravi Kumar", "attendee"),
        PersonRef("meera@contoso.example", "Meera Iyer", "attendee"),
        PersonRef("asha@acme.com", "Asha Rao", "attendee"),
    ]
    start = now - timedelta(weeks=weeks_ago)
    await pipe.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id=f"ev-{ext}",
                occurred_at=start,
                ends_at=start + timedelta(hours=1),
                thread_id=series,
                subject="Weekly sync",
                people=people,
                extra={},
            ),
            NormalizedItem(
                source="transcript",
                external_id=f"tr-{ext}",
                occurred_at=start,
                subject="Transcript: Weekly sync",
                body_text=(
                    "[00:00] Test CEO: Let's review the Q1 plan.\n[12:30] Ravi Kumar: On hiring..."
                ),
            ),
        ]
    )
    await pipe.commit()
    event = await db.scalar(select(SourceItem).where(SourceItem.external_id == f"ev-{ext}"))
    transcript = await db.scalar(select(SourceItem).where(SourceItem.external_id == f"tr-{ext}"))
    meeting = Meeting(
        principal_id=principal.id,
        calendar_item_id=event.id,
        transcript_status="available",
        transcript_item_ids=[transcript.id],
    )
    db.add(meeting)
    await db.commit()
    return event, meeting


async def test_digest_has_chapters_and_key_questions(db, principal):
    _event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}")
    llm = FakeLLM({"post-meeting digest": lambda kw: DIGEST})
    await generate_digest(db, llm, principal, meeting)
    await db.commit()
    assert "chapters" in llm.calls[0]["system"][0]["text"]
    await db.refresh(meeting)
    assert [c["title"] for c in meeting.digest["chapters"]] == ["Q1 plan", "Hiring"]
    assert meeting.digest["key_questions"][1] == {
        "question": "Second designer?",
        "answered": False,
        "answer": None,
    }


async def test_old_style_digest_still_validates(db, principal):
    """A model reply without the new fields (or a digest stored before) still works."""
    _event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}")
    old = {k: v for k, v in DIGEST.items() if k not in ("chapters", "key_questions")}
    await generate_digest(db, FakeLLM({"post-meeting digest": lambda kw: old}), principal, meeting)
    await db.commit()
    await db.refresh(meeting)
    assert meeting.digest["chapters"] == [] and meeting.digest["key_questions"] == []


async def test_recurring_meeting_prep_recaps_last_session(db, principal):
    series = f"s-{uuid.uuid4()}"
    _last, last_meeting = await _series(db, principal, series=series, weeks_ago=1)
    await generate_digest(
        db, FakeLLM({"post-meeting digest": lambda kw: DIGEST}), principal, last_meeting
    )
    await db.commit()
    # Next week's occurrence, not yet held.
    now = datetime.now(timezone.utc)
    pipe = make_pipeline(db, principal, None)
    await pipe.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id=f"ev-next-{series}",
                occurred_at=now + timedelta(days=1),
                ends_at=now + timedelta(days=1, hours=1),
                thread_id=series,
                subject="Weekly sync",
                people=[PersonRef("ravi@contoso.example", "Ravi Kumar", "attendee")],
                extra={},
            )
        ]
    )
    await pipe.commit()
    upcoming = await db.scalar(
        select(SourceItem).where(SourceItem.external_id == f"ev-next-{series}")
    )

    found = await previous_in_series(db, principal, upcoming)
    assert found is not None
    prev, _m, still_open = found
    assert prev.thread_id == series and [c.description for c in still_open] == ["Send hiring plan"]

    context, sources = await build_prep_context(db, principal, upcoming)
    assert "This is a recurring meeting" in context
    assert (
        "action: Send hiring plan" in context
        and "question: Do we need a second designer?" in context
    )
    assert str(prev.id) in sources

    pack = {
        "summary": "Weekly sync.",
        "suggested_objective": "Close hiring.",
        "attendees": [],
        "open_items": [],
        "talking_points": [],
        "risks": [],
        "last_time": "Agreed the Q1 plan.",
        "carried_over": ["Ravi: send hiring plan"],
    }
    llm = FakeLLM({"prepare a CEO": lambda kw: pack})
    meeting = await generate_prep(db, llm, principal, upcoming)
    assert "carried_over" in llm.calls[0]["system"][0]["text"]
    assert meeting.prep["carried_over"] == ["Ravi: send hiring plan"]
    # Once done, the action no longer carries over.
    c = await db.scalar(select(Commitment).where(Commitment.meeting_id == last_meeting.id))
    c.status = "done"
    await db.commit()
    assert (await previous_in_series(db, principal, upcoming))[2] == []


async def test_recap_email_is_queued_for_internal_attendees_only(client, login, db, principal):
    event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}")
    url = f"/api/v1/meetings/{event.id}/recap"
    headers = {"x-csrf-token": login}
    r = await client.post(url, json={}, headers=headers)
    assert r.status_code == 409  # no digest yet

    meeting.digest = {**DIGEST, "version": "test"}
    await db.commit()
    r = await client.post(url, json={}, headers=headers)
    assert r.status_code == 201, r.text
    body = r.json()
    assert sorted(body["to"]) == ["meera@contoso.example", "ravi@contoso.example"]  # not acme.com
    approval = await db.get(Approval, uuid.UUID(body["approval_id"]))
    assert approval.status == "pending" and approval.tool == "send_email"
    assert approval.payload["subject"] == "Weekly sync recap"
    assert approval.payload["body"] == "Thanks all. Decisions: ..."
    assert "asha@acme.com" not in approval.payload["to"]

    # A chosen subset, with an edited body; an external address can't be slipped in.
    r = await client.post(
        url,
        json={"to": ["Ravi@contoso.example", "asha@acme.com"], "body": "Short recap."},
        headers=headers,
    )
    assert r.status_code == 201 and r.json()["to"] == ["ravi@contoso.example"]
    r = await client.post(url, json={"to": ["asha@acme.com"]}, headers=headers)
    assert r.status_code == 422
    # CSRF and ownership.
    assert (await client.post(url, json={})).status_code == 403
    assert (
        await client.post(f"/api/v1/meetings/{uuid.uuid4()}/recap", json={}, headers=headers)
    ).status_code == 404
