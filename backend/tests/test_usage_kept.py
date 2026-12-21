"""AI usage outlives deleted chats (2026-12-21): deleting a chat keeps its cost in usage history
and in the monthly limit, without its content."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import delete, select

from app.agent import conversations
from app.agent.allowance import month_spend
from app.agent.spend import keep, meeting_spend, month_bounds, spend_rows, summarise
from app.db.models import ConversationMessage, UsageKept

USAGE = {"input_tokens": 120_000, "output_tokens": 8_000}


async def _total(db, pid) -> float:
    start, end = month_bounds(None)
    return round(summarise(await spend_rows(db, start, end, pid))["cost_usd"], 6)


async def test_deleting_a_chat_keeps_its_usage_and_limit(client, login, db, principal):
    h = {"x-csrf-token": login}
    pid = principal.id
    await db.execute(delete(UsageKept).where(UsageKept.principal_id == pid))
    before_total, before_limit = (
        await _total(db, pid),
        await month_spend(db, pid, datetime.now(timezone.utc)),
    )
    conv = await conversations.get_or_create(db, pid, None, "Budget questions")
    db.add_all(
        [
            ConversationMessage(
                conversation_id=conv.id,
                role="user",
                content=[{"type": "text", "text": "secret plan"}],
                visible=True,
                meta={"text": "secret plan"},
            ),
            ConversationMessage(
                conversation_id=conv.id,
                role="assistant",
                content=[{"type": "text", "text": "Here it is."}],
                visible=True,
                meta={"text": "Here it is.", "model": "claude-opus-5-5", "usage": USAGE},
            ),
        ]
    )
    await db.commit()
    with_chat = await _total(db, pid)
    limit_with_chat = await month_spend(db, pid, datetime.now(timezone.utc))
    assert with_chat > before_total and limit_with_chat > before_limit

    r = await client.delete(f"/api/v1/chat/conversations/{conv.id}", headers=h)
    assert r.json() == {"status": "deleted"}
    db.expire_all()
    assert await _total(db, pid) == with_chat
    assert round(await month_spend(db, pid, datetime.now(timezone.utc)), 6) == round(
        limit_with_chat, 6
    )
    kept = (await db.scalars(select(UsageKept).where(UsageKept.principal_id == pid))).all()
    assert len(kept) == 1
    k = kept[0]
    assert (k.kind, k.source, k.replies, k.model) == ("chat", "chat_deleted", 1, "claude-opus-5-5")
    assert k.input_tokens == 120_000 and k.output_tokens == 8_000
    # Numbers only: no column holds any of the chat's text.
    assert "secret" not in repr({c.name: getattr(k, c.name) for c in UsageKept.__table__.columns})
    await db.execute(delete(UsageKept).where(UsageKept.principal_id == pid))
    await db.commit()


async def test_keep_groups_and_skips_empty(db, principal):
    now = datetime.now(timezone.utc)
    rows = [
        meeting_spend(principal.id, {"usage": USAGE, "model": "claude-opus-5-5"}, now),
        meeting_spend(principal.id, {"usage": USAGE, "model": "claude-opus-5-5"}, now),
        meeting_spend(principal.id, {"no": "usage"}, now),
        None,
    ]
    kept = await keep(db, rows, "meeting_notes_dropped")
    await db.flush()
    got = (
        await db.scalars(
            select(UsageKept).where(
                UsageKept.principal_id == principal.id,
                UsageKept.source == "meeting_notes_dropped",
            )
        )
    ).all()
    assert len(got) == 1 and got[0].input_tokens == 240_000
    assert abs(float(got[0].cost_usd) - kept) < 1e-6 and kept > 0
    await db.rollback()
