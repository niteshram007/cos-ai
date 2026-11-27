"""Chat with the Chief of Staff agent, streamed over Server-Sent Events."""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agent import conversations
from app.agent.runtime import ChatAgent, LLMClient, TurnRecord
from app.agent.tools.memory_tools import MEMORY_TOOLS
from app.agent.tools.registry import ToolContext
from app.api.deps import CurrentSession, DbDep, SettingsDep
from app.db.models import Conversation, ConversationMessage, Principal
from app.db.session import get_sessionmaker
from app.ingestion.embeddings import get_embedder

log = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"])

_CITATION = re.compile(r"\[\[([0-9a-f-]{36})\]\]")


@lru_cache
def _anthropic_client(api_key: str | None) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key=api_key, max_retries=3)


def get_llm_client(settings: SettingsDep) -> LLMClient:
    if not settings.anthropic_api_key:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "ANTHROPIC_API_KEY is not configured"
        )
    return _anthropic_client(settings.anthropic_api_key)


LLMDep = Annotated[LLMClient, Depends(get_llm_client)]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4_000)
    conversation_id: uuid.UUID | None = None


def _sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()


@router.post("")
async def chat(
    body: ChatRequest, session: CurrentSession, settings: SettingsDep, llm: LLMDep
) -> StreamingResponse:
    principal_id = session.principal_uuid

    async def stream() -> AsyncIterator[bytes]:
        # The request-scoped DB session closes before a streamed body is sent; use our own.
        async with get_sessionmaker()() as db:
            principal = await db.get(Principal, principal_id)
            conv = await conversations.get_or_create(
                db, principal_id, body.conversation_id, body.message
            )
            if principal is None or conv is None:
                yield _sse("error", {"message": "Conversation not found."})
                return
            history = await conversations.load_history(db, conv.id)
            await db.commit()
            yield _sse("conversation", {"id": str(conv.id), "title": conv.title})

            ctx = ToolContext(db=db, principal=principal, embedder=get_embedder())
            agent = ChatAgent(llm, settings, MEMORY_TOOLS)
            records: list[TurnRecord] = []
            try:
                async for event in agent.run(ctx, history, body.message, records):
                    if event.type == "done":
                        final = next((r for r in reversed(records) if r.role == "assistant"), None)
                        if final is not None:
                            final.meta["citations"] = event.data["citations"]
                    yield _sse(event.type, event.data)
            finally:
                # Persist whatever was produced, even if the client disconnected mid-stream.
                await conversations.persist(db, conv.id, records)
                conv.updated_at = func.now()
                await db.commit()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations")
async def list_conversations(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    rows = await db.scalars(
        select(Conversation)
        .where(Conversation.principal_id == session.principal_uuid)
        .order_by(Conversation.updated_at.desc())
        .limit(50)
    )
    return {
        "conversations": [
            {"id": str(c.id), "title": c.title, "updated_at": c.updated_at.isoformat()}
            for c in rows
        ]
    }


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    conv = await db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.principal_id == session.principal_uuid
        )
    )
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    rows = await db.scalars(
        select(ConversationMessage)
        .where(
            ConversationMessage.conversation_id == conv.id, ConversationMessage.visible.is_(True)
        )
        .order_by(ConversationMessage.id)
    )
    # Merge consecutive assistant texts (text before/after tool calls) into one reply.
    messages: list[dict[str, Any]] = []
    for r in rows:
        text = r.meta.get("text", "")
        if r.role == "assistant" and messages and messages[-1]["role"] == "assistant":
            messages[-1]["text"] += text
            messages[-1]["citations"].update(r.meta.get("citations") or {})
        else:
            messages.append(
                {"role": r.role, "text": text, "citations": dict(r.meta.get("citations") or {})}
            )
    for m in messages:
        used = set(_CITATION.findall(m["text"]))
        m["citations"] = {k: v for k, v in m["citations"].items() if k in used}
    return {"id": str(conv.id), "title": conv.title, "messages": messages}
