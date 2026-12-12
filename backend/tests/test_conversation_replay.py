"""History replay: unchanged while the prompt cache is warm, condensed before the latest pause."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agent import conversations
from app.db.models import ConversationMessage

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
DOC = {
    "type": "cos_document",
    "document_id": "6f0c1d1e-0000-4000-8000-000000000001",
    "filename": "contract.pdf",
}


async def add(db, conv, role, content, at, visible=True):
    db.add(
        ConversationMessage(
            conversation_id=conv.id,
            role=role,
            content=content,
            visible=visible,
            meta={},
            created_at=at,
        )
    )
    await db.flush()


async def turn_with_tool(db, conv, at, question, answer, attach=False):
    """A turn that used a tool: user, assistant(tool_use), user(hidden tool_result), assistant."""
    user = ([DOC] if attach else []) + [{"type": "text", "text": question}]
    await add(db, conv, "user", user, at)
    await add(
        db,
        conv,
        "assistant",
        [
            {"type": "thinking", "thinking": "…", "signature": "sig"},
            {"type": "text", "text": "Let me check."},
            {
                "type": "tool_use",
                "id": f"t{at.minute}",
                "name": "search_memory",
                "input": {"q": "x"},
            },
        ],
        at,
    )
    await add(
        db,
        conv,
        "user",
        [{"type": "tool_result", "tool_use_id": f"t{at.minute}", "content": "BIG RESULT " * 500}],
        at,
        visible=False,
    )
    await add(
        db, conv, "assistant", [{"type": "text", "text": answer, "citations": [{"x": 1}]}], at
    )


@pytest.mark.no_microsoft
async def test_warm_conversation_is_replayed_unchanged(db, principal):
    conv = await conversations.get_or_create(db, principal.id, None, "Q1")
    await turn_with_tool(db, conv, T0, "Q1", "A1")
    await turn_with_tool(db, conv, T0 + timedelta(minutes=2), "Q2", "A2")

    out = await conversations.load_history(db, conv.id, now=T0 + timedelta(minutes=4))
    assert len(out) == 8
    assert out[1]["content"][2]["type"] == "tool_use"  # nothing dropped
    assert out[2]["content"][0]["type"] == "tool_result"


@pytest.mark.no_microsoft
async def test_turns_before_a_pause_are_condensed(db, principal, monkeypatch):
    async def fake_api_block(doc):  # the document would be sent whole
        raise AssertionError("an old document must not be expanded")

    monkeypatch.setattr("app.documents.service.api_block", fake_api_block)
    conv = await conversations.get_or_create(db, principal.id, None, "Q1")
    await turn_with_tool(db, conv, T0, "Q1 about the contract", "A1", attach=True)
    later = T0 + timedelta(hours=2)
    await turn_with_tool(db, conv, later, "Q2", "A2")

    # Shortly after the second turn: the first turn (before the 2-hour pause) is condensed, the
    # second one is replayed as it was.
    out = await conversations.load_history(db, conv.id, now=later + timedelta(minutes=1))
    assert [m["role"] for m in out] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    first_user, first_answer = out[0]["content"], out[1]["content"]
    assert "contract.pdf" in first_user[0]["text"] and "read_document" in first_user[0]["text"]
    assert first_user[1] == {"type": "text", "text": "Q1 about the contract"}
    assert first_answer == [
        {"type": "text", "text": "Let me check."},
        {"type": "text", "text": "A1"},
    ]
    assert "BIG RESULT" not in str(out[:2])
    assert out[3]["content"][2]["type"] == "tool_use"  # second turn untouched

    # The cut is stable: asking again a minute later gives the same prefix (cache stays valid).
    again = await conversations.load_history(db, conv.id, now=later + timedelta(minutes=2))
    assert again == out

    # After another pause everything so far is condensed.
    cold = await conversations.load_history(db, conv.id, now=later + timedelta(hours=1))
    assert [m["role"] for m in cold] == ["user", "assistant", "user", "assistant"]
    assert "BIG RESULT" not in str(cold)


@pytest.mark.no_microsoft
async def test_condensed_history_stays_valid(db, principal):
    conv = await conversations.get_or_create(db, principal.id, None, "Q1")
    # A turn that got no answer (e.g. an error) right before a pause.
    await add(db, conv, "user", [{"type": "text", "text": "unanswered"}], T0)
    await add(db, conv, "user", [{"type": "text", "text": "Q2"}], T0 + timedelta(hours=1))
    await add(db, conv, "assistant", [{"type": "text", "text": "A2"}], T0 + timedelta(hours=1))

    out = await conversations.load_history(db, conv.id, now=T0 + timedelta(hours=1, minutes=1))
    roles = [m["role"] for m in out]
    assert roles == ["user", "assistant"]  # the two user messages are merged, never back to back
    assert [b["text"] for b in out[0]["content"]] == ["unanswered", "Q2"]
