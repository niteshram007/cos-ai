"""Commitments API: the detail fields the two-pane commitments page shows."""

import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.connectors.base import NormalizedItem, PersonRef
from app.db.models import Commitment, Meeting, SourceItem
from app.ingestion.service import make_pipeline


async def _items(db, principal):
    now = datetime.now(timezone.utc)
    pipe = make_pipeline(db, principal, None)
    await pipe.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id="ev-commit",
                occurred_at=now - timedelta(hours=2),
                ends_at=now - timedelta(hours=1),
                subject="Acme QBR",
                people=[PersonRef("asha@acme.com", "Asha Rao", "attendee")],
            ),
            NormalizedItem(
                source="mail",
                external_id="mail-commit",
                occurred_at=now - timedelta(days=1),
                subject="Acme renewal pricing",
                body_text="Can you send the revised pricing?",
                people=[PersonRef("asha@acme.com", "Asha Rao", "from")],
                web_link="https://outlook/x",
            ),
        ]
    )
    await pipe.commit()
    event = await db.scalar(select(SourceItem).where(SourceItem.external_id == "ev-commit"))
    mail = await db.scalar(select(SourceItem).where(SourceItem.external_id == "mail-commit"))
    meeting = Meeting(principal_id=principal.id, calendar_item_id=event.id)
    db.add(meeting)
    await db.commit()
    return event, mail, meeting


async def test_commitment_detail_fields(db, principal, client, login):
    event, mail, meeting = await _items(db, principal)
    from_meeting = Commitment(
        principal_id=principal.id,
        meeting_id=meeting.id,
        direction="owed_to_me",
        counterparty_name="Asha Rao",
        description="Confirm legal review",
        origin="meeting",
    )
    from_mail = Commitment(
        principal_id=principal.id,
        source_item_id=mail.id,
        direction="i_owe",
        counterparty_name="Asha Rao",
        description="Send revised pricing",
        due_date=date(2026, 12, 3),
        origin="extracted",
        confidence=0.9,
    )
    db.add_all([from_meeting, from_mail])
    await db.commit()

    lists = (await client.get("/api/v1/commitments?status=all")).json()
    owed = lists["owed_to_me"][0]
    assert owed["meeting"] == {
        "id": str(event.id),
        "subject": "Acme QBR",
        "starts_at": event.occurred_at.isoformat(),
    }
    assert owed["source"] is None and owed["completed_at"] is None
    assert owed["updated_at"] and owed["created_at"]

    owe = lists["i_owe"][0]
    assert owe["meeting"] is None
    assert owe["source"]["subject"] == "Acme renewal pricing"
    assert owe["source"]["occurred_at"] == mail.occurred_at.isoformat()
    assert owe["confidence"] == 0.9 and owe["user_edited"] is False

    # Single commitment, for links to /app/commitments?id=...
    one = (await client.get(f"/api/v1/commitments/{from_mail.id}")).json()
    assert one["id"] == str(from_mail.id) and one["description"] == "Send revised pricing"

    r = await client.patch(
        f"/api/v1/commitments/{from_mail.id}",
        json={"status": "done", "description": "Send revised pricing to Asha"},
        headers={"x-csrf-token": login},
    )
    assert r.json() == {"id": str(from_mail.id), "status": "done"}
    one = (await client.get(f"/api/v1/commitments/{from_mail.id}")).json()
    assert one["completed_at"] and one["user_edited"] is True
    assert one["description"] == "Send revised pricing to Asha"
    assert (await client.get("/api/v1/commitments")).json()["i_owe"] == []


async def test_commitment_detail_is_owner_only(db, principal, client, login):
    from app.auth.principals import upsert_principal

    assert (await client.get(f"/api/v1/commitments/{uuid.uuid4()}")).status_code == 404
    someone = await upsert_principal(
        db,
        tenant_id=principal.tenant_id,
        aad_object_id=f"oid-{uuid.uuid4()}",
        email="someone@contoso.example",
        display_name="Someone Else",
    )
    theirs = Commitment(
        principal_id=someone.id, direction="i_owe", description="Theirs", origin="manual"
    )
    db.add(theirs)
    await db.commit()
    assert (await client.get(f"/api/v1/commitments/{theirs.id}")).status_code == 404
