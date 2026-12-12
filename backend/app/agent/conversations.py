"""Conversation storage and replay.

Token use on replay: Claude's prompt cache keeps a conversation's prefix for about five minutes,
during which replaying it costs a small fraction of the normal price. After a longer pause the
whole history is paid for again, so turns from before the most recent pause are replayed
*condensed*: only the visible text of each turn, tool calls and their (often large) results
dropped, and attached PDFs/text files as a one-line note (the model can call read_document again).
The cut-off is derived from stored timestamps only, so it is the same on every turn until the next
pause and the cached prefix stays valid in between. Turns since the pause are replayed unchanged.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.runtime import TurnRecord
from app.db.models import Conversation, ConversationMessage

MAX_HISTORY_MESSAGES = 60
# A pause longer than the prompt-cache lifetime (5 minutes) means the next turn re-sends the whole
# history at full price anyway; turns before it are condensed from then on.
CACHE_PAUSE = timedelta(minutes=5)


async def get_or_create(
    db: AsyncSession, principal_id: uuid.UUID, conversation_id: uuid.UUID | None, first_text: str
) -> Conversation | None:
    if conversation_id is not None:
        return await db.scalar(
            select(Conversation).where(
                Conversation.id == conversation_id, Conversation.principal_id == principal_id
            )
        )
    conv = Conversation(principal_id=principal_id, title=first_text.strip()[:80] or "New chat")
    db.add(conv)
    await db.flush()
    return conv


async def load_history(
    db: AsyncSession, conversation_id: uuid.UUID, now: datetime | None = None
) -> list[dict[str, Any]]:
    """API messages for replay. Trimmed to whole user-turn boundaries; turns before the most
    recent pause are condensed (see the module docstring)."""
    rows = list(
        await db.scalars(
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.id)
        )
    )
    # Proactive notices are for the person, not the model (see app.agent.followups).
    rows = [r for r in rows if (r.meta or {}).get("kind") != "notice"]
    if len(rows) > MAX_HISTORY_MESSAGES:
        rows = rows[-MAX_HISTORY_MESSAGES:]
        # Start at a visible user message so tool_use/tool_result pairs are never split.
        while rows and not (rows[0].role == "user" and rows[0].visible):
            rows.pop(0)
    cut = _pause_cut(rows, now or datetime.now(timezone.utc))
    out = _condense(rows[:cut])
    for r in rows[cut:]:
        msg = {"role": r.role, "content": await _expand(db, r.content)}
        if out and out[-1]["role"] == msg["role"]:  # e.g. an unanswered turn before the pause
            out[-1] = {
                "role": msg["role"],
                "content": _blocks(out[-1]["content"]) + _blocks(msg["content"]),
            }
        else:
            out.append(msg)
    return out


def _pause_cut(rows: list[ConversationMessage], now: datetime) -> int:
    """Index of the first row replayed unchanged: the visible user message that follows the most
    recent pause longer than CACHE_PAUSE, or len(rows) when the pause is right now."""
    if not rows:
        return 0
    if now - rows[-1].created_at > CACHE_PAUSE:
        return len(rows)
    for i in range(len(rows) - 1, 0, -1):
        r = rows[i]
        if r.role == "user" and r.visible and r.created_at - rows[i - 1].created_at > CACHE_PAUSE:
            return i
    return 0


def _blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return list(content or [])


def _condensed_blocks(role: str, content: Any) -> list[dict[str, Any]]:
    """The visible part of a stored message: text, images, and a note for each document."""
    out: list[dict[str, Any]] = []
    for b in _blocks(content):
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind == "text" and str(b.get("text") or "").strip():
            out.append({"type": "text", "text": b["text"]})  # citations dropped with their sources
        elif kind == "cos_document":
            out.append({"type": "text", "text": document_note(b)})
        elif kind == "image" and role == "user":
            out.append(b)
    return out


def document_note(block: dict[str, Any]) -> str:
    return (
        f"[Earlier in this conversation the user attached {block.get('filename') or 'a document'} "
        f"(document id {block.get('document_id')}). Its content isn't repeated here; call "
        "read_document with this id if you need it again.]"
    )


def _condense(rows: list[ConversationMessage]) -> list[dict[str, Any]]:
    """Turns before the pause: visible user text and the assistant's text, consecutive messages of
    the same role merged (dropping tool results leaves assistant steps next to each other)."""
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.role == "user" and not r.visible:
            continue  # tool results
        blocks = _condensed_blocks(r.role, r.content)
        if not blocks:
            continue
        if out and out[-1]["role"] == r.role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": r.role, "content": blocks})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


async def _expand(db: AsyncSession, content: Any) -> Any:
    """Replace stored document references with the content Claude reads."""
    if not isinstance(content, list) or not any(
        isinstance(b, dict) and b.get("type") == "cos_document" for b in content
    ):
        return content
    from app.db.models import Document
    from app.documents.service import api_block

    out = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "cos_document":
            doc = await db.get(Document, uuid.UUID(block["document_id"]))
            if doc is None:
                out.append(
                    {"type": "text", "text": f"[Document {block.get('filename')} was deleted]"}
                )
                continue
            try:
                out.append(await api_block(doc))
            except OSError:
                out.append({"type": "text", "text": f"[Document {doc.filename} is unavailable]"})
        else:
            out.append(block)
    return out


async def persist(db: AsyncSession, conversation_id: uuid.UUID, records: list[TurnRecord]) -> None:
    for r in records:
        db.add(
            ConversationMessage(
                conversation_id=conversation_id,
                role=r.role,
                content=r.content,
                visible=r.visible,
                meta=r.meta,
            )
        )
    await db.flush()
