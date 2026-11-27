from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.runtime import TurnRecord
from app.db.models import Conversation, ConversationMessage

MAX_HISTORY_MESSAGES = 60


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


async def load_history(db: AsyncSession, conversation_id: uuid.UUID) -> list[dict[str, Any]]:
    """API messages for replay, unchanged. Trimmed to whole user-turn boundaries."""
    rows = list(
        await db.scalars(
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.id)
        )
    )
    if len(rows) > MAX_HISTORY_MESSAGES:
        rows = rows[-MAX_HISTORY_MESSAGES:]
        # Start at a visible user message so tool_use/tool_result pairs are never split.
        while rows and not (rows[0].role == "user" and rows[0].visible):
            rows.pop(0)
    return [{"role": r.role, "content": r.content} for r in rows]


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
