"""Chat with the Chief of Staff agent, streamed over Server-Sent Events."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from functools import lru_cache
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anthropic
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select

from app.actions.tools import ACTION_TOOLS
from app.agent import allowance, conversations
from app.agent import home as home_cards
from app.agent.capabilities import microsoft_connected, tools_for
from app.agent.home_tools import HOME_TOOLS
from app.agent.knowledge import (
    KNOWLEDGE_TOOLS,
    PROMPT_FACTS,
    knowledge_block,
    knowledge_hash,
    list_facts,
)
from app.agent.people_tools import PEOPLE_TOOLS
from app.agent.promise_tools import PROMISE_TOOLS
from app.agent.prompts import PROMPT_VERSION, light_system_prompt
from app.agent.providers import ChatProvider, provider_for
from app.agent.recall_tools import RECALL_TOOLS
from app.agent.router import Route, history_uses_tools, route
from app.agent.runtime import ChatAgent, LLMClient, TurnRecord
from app.agent.situation import build_situation, situation_text
from app.agent.spend import keep_conversations
from app.agent.task_tools import TASK_TOOLS
from app.agent.tools.memory_tools import MEMORY_TOOLS
from app.agent.tools.registry import ToolContext
from app.api.deps import CurrentSession, DbDep, RedisDep, SettingsDep
from app.connectors.microsoft.factory import delegated_graph_client
from app.core.config import Settings
from app.core.sse import with_keepalive
from app.db.models import Conversation, ConversationMessage, Document, Principal, Task
from app.db.session import get_sessionmaker
from app.documents.service import api_block, reference_block
from app.documents.tools import DOCUMENT_TOOLS
from app.ingestion.embeddings import get_embedder
from app.realtime.bus import publish_user
from app.taskengine.enqueue import get_task_enqueue
from app.taskengine.service import Enqueue

log = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"])

_CITATION = re.compile(r"\[\[([0-9a-f-]{36})\]\]")
CHAT_TOOLS = [
    *MEMORY_TOOLS,
    *HOME_TOOLS,
    *PEOPLE_TOOLS,
    *ACTION_TOOLS,
    *KNOWLEDGE_TOOLS,
    *TASK_TOOLS,
    *DOCUMENT_TOOLS,
    *PROMISE_TOOLS,
    *RECALL_TOOLS,
]


@lru_cache
def _anthropic_client(api_key: str | None, workspace_id: str | None) -> anthropic.AsyncAnthropic:
    headers = {"anthropic-workspace-id": workspace_id} if workspace_id else {}
    return anthropic.AsyncAnthropic(api_key=api_key, max_retries=3, default_headers=headers)


def get_llm_client(settings: SettingsDep) -> LLMClient:
    if not settings.anthropic_api_key:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "ANTHROPIC_API_KEY is not configured"
        )
    return _anthropic_client(settings.anthropic_api_key, settings.anthropic_workspace_id)


LLMDep = Annotated[LLMClient, Depends(get_llm_client)]


def get_chat_llm(settings: SettingsDep) -> LLMClient | None:
    """The organisation's Claude client for chat, or None when the server has no key (people
    with their own key or a model endpoint can still chat; see app.agent.providers)."""
    if not settings.anthropic_api_key:
        return None
    return _anthropic_client(settings.anthropic_api_key, settings.anthropic_workspace_id)


ChatLLMDep = Annotated[LLMClient | None, Depends(get_chat_llm)]
NO_MODEL = (
    "No AI model is set up for you. Ask an administrator, or add your own key in "
    "Settings → AI model."
)


async def _provider(
    principal_id: uuid.UUID, settings: Settings, org: LLMClient | None
) -> ChatProvider:
    async with get_sessionmaker()() as db:
        principal = await db.get(Principal, principal_id)
        if principal is None:
            return ChatProvider("org", org, "Claude")
        provider = await provider_for(db, principal, settings)
    if provider.kind == "org":
        provider.client = org  # the injected client (tests override it)
    return provider


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4_000)
    conversation_id: uuid.UUID | None = None
    # Library documents to attach to this message (uploaded first via POST /documents).
    document_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5)
    # The sending tab's id: echoed in the `conversation.updated` live event so the tab that
    # sent the message can ignore it while the person's other devices refresh.
    client_id: str | None = Field(default=None, max_length=64)
    # "auto" (or absent): the router picks the model per message. Otherwise one of
    # GET /chat/models, used for this message with the full set of tools.
    model: str | None = Field(default=None, max_length=64)
    # Cards the person selected on the chat home (daily brief, commitments, to-do, planner):
    # their current data travels with this message and the agent answers from it.
    cards: list[Literal["brief", "commitments", "todo", "planner"]] = Field(
        default_factory=list, max_length=4
    )


# Tools that only read: a home-card answer that used nothing else may be reused (below).
_READ_ONLY = {
    "get_overview",
    "search_memory",
    "get_item",
    "get_thread",
    "get_calendar",
    "get_meeting",
    "recent_emails",
    "find_person",
    "recall_memory",
    "list_promises",
}
ANSWER_TTL = 3 * 3600


def _answer_key(principal_id: uuid.UUID, message: str, cards: Sequence[str], data: str) -> str:
    raw = "\x1f".join([PROMPT_VERSION, message.strip().lower(), ",".join(sorted(cards)), data])
    return f"homeans:{principal_id}:{hashlib.sha256(raw.encode()).hexdigest()[:40]}"


def _reusable(records: list[TurnRecord]) -> str | None:
    """The answer text, if this turn only read (no action, approval or memory change)."""
    for r in records:
        if r.role != "assistant":
            continue
        for b in r.content:
            if b.get("type") == "tool_use" and b.get("name") not in _READ_ONLY:
                return None
    final = next((r for r in reversed(records) if r.role == "assistant"), None)
    if final is None or final.meta.get("stop_reason") != "end_turn":
        return None
    text = str(final.meta.get("text") or "").strip()
    return text or None


MODEL_LABELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
}


@router.get("/home")
async def home(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    """The chat home's cards, built from the database (no AI call)."""
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    cards = await home_cards.build_cards(db, principal)
    return {"cards": [c.view() for c in cards], "headline": home_cards.headline(cards)}


@router.get("/models")
async def chat_models(
    session: CurrentSession, settings: SettingsDep, org: ChatLLMDep
) -> dict[str, Any]:
    """The models a person can choose in chat; "auto" is the default. With a model endpoint
    (Settings → AI model) there is nothing to choose: `models` is empty and `provider` names it."""
    provider = await _provider(session.principal_uuid, settings, org)
    models = (
        []
        if provider.is_endpoint
        else [{"id": m, "label": MODEL_LABELS.get(m, m)} for m in settings.chat_models]
    )
    return {
        "default": "auto",
        "models": models,
        "provider": {
            "kind": provider.kind,
            "label": provider.label,
            "available": provider.client is not None,
        },
    }


def _sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()


@router.post("")
async def chat(
    body: ChatRequest,
    session: CurrentSession,
    settings: SettingsDep,
    org_llm: ChatLLMDep,
    redis: RedisDep,
    enqueue_task: Annotated[Enqueue, Depends(get_task_enqueue)],
) -> StreamingResponse:
    principal_id = session.principal_uuid
    provider = await _provider(principal_id, settings, org_llm)
    if provider.client is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NO_MODEL)
    llm = provider.client
    # A model endpoint has one model: the picker's choice doesn't apply.
    chosen = None if body.model in (None, "", "auto") or provider.is_endpoint else body.model
    if chosen is not None and chosen not in settings.chat_models:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "unknown model")
    key = f"chatrate:{principal_id}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, 600)
    if count > settings.chat_rate_limit_per_10min:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests; try again shortly."
        )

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

            ceo_texts = [
                b.get("text", "")
                for m in history
                if m["role"] == "user"
                for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "text"
            ] + [body.message]
            records: list[TurnRecord] = []
            attachments = []
            for doc_id in body.document_ids:
                doc = await db.get(Document, doc_id)
                if doc is None or doc.principal_id != principal_id:
                    yield _sse("error", {"message": "An attached document was not found."})
                    return
                if doc.conversation_id is None:
                    doc.conversation_id = conv.id
                attachments.append((await api_block(doc), reference_block(doc)))
            first_name = (principal.display_name or principal.email.split("@")[0]).split()[0]
            decision = (
                route(
                    body.message,
                    first_name=first_name.capitalize(),
                    has_attachments=bool(attachments),
                    history_has_tools=history_uses_tools(history),
                    new_conversation=not history,
                    now_local=local_now(principal.timezone),
                )
                if settings.router_enabled
                else Route("standard", "router disabled")
            )
            if chosen is not None and decision.tier in ("local", "light"):
                # A model the person picked answers every message, with tools.
                decision = Route("standard", "model chosen")
            cards = list(dict.fromkeys(body.cards))
            card_data: list[home_cards.CardData] = []
            answer_key: str | None = None
            if cards:
                # Selected home cards: the data is in the message, so the standard tier
                # answers in one pass (no local/light shortcut, no "deep" upgrade from words
                # like "brief" or "plan").
                if chosen is None:
                    decision = Route("standard", "home cards")
                card_data = await home_cards.build_cards(db, principal, cards)
                if not history and not attachments and chosen is None:
                    answer_key = _answer_key(
                        principal_id, body.message, cards, home_cards.data_hash(card_data)
                    )
                    reused = await redis.get(answer_key)
                    if reused:
                        # The same question about the same, unchanged data: the earlier answer
                        # again, with no AI call.
                        text = reused.decode() if isinstance(reused, bytes) else str(reused)
                        yield _sse("route", {"tier": "local", "model": None})
                        yield _sse("text", {"text": text})
                        yield _sse("done", {"citations": {}})
                        await conversations.persist(
                            db,
                            conv.id,
                            [
                                TurnRecord(
                                    "user",
                                    [{"type": "text", "text": body.message}],
                                    visible=True,
                                    meta={"text": body.message, "cards": cards},
                                ),
                                TurnRecord(
                                    "assistant",
                                    [{"type": "text", "text": text}],
                                    visible=True,
                                    meta={"text": text, "tier": "local", "reused": True},
                                ),
                            ],
                        )
                        conv.updated_at = func.now()
                        await db.commit()
                        return
            if decision.tier == "local" and decision.reply is not None:
                # Answered on the server: no AI call, no tokens.
                yield _sse("route", {"tier": "local", "model": None})
                yield _sse("text", {"text": decision.reply})
                yield _sse("done", {"citations": {}})
                await conversations.persist(
                    db,
                    conv.id,
                    [
                        TurnRecord(
                            "user",
                            [{"type": "text", "text": body.message}],
                            visible=True,
                            meta={"text": body.message},
                        ),
                        TurnRecord(
                            "assistant",
                            [{"type": "text", "text": decision.reply}],
                            visible=True,
                            meta={"text": decision.reply, "tier": "local", "model": None},
                        ),
                    ],
                )
                conv.updated_at = func.now()
                await db.commit()
                return
            if provider.kind == "org":
                state = await allowance.status(db, redis, principal_id)
                if state["reached"]:
                    # This month's AI allowance on the organisation's key is used up: a short
                    # notice instead of a model call (it isn't counted as a reply).
                    text = allowance.notice(state)
                    yield _sse("route", {"tier": "local", "model": None})
                    yield _sse("text", {"text": text})
                    yield _sse("done", {"citations": {}})
                    await conversations.persist(
                        db,
                        conv.id,
                        [
                            TurnRecord(
                                "user",
                                [{"type": "text", "text": body.message}],
                                visible=True,
                                meta={"text": body.message},
                            ),
                            TurnRecord(
                                "assistant",
                                [{"type": "text", "text": text}],
                                visible=True,
                                meta={"text": text, "kind": "notice", "tier": "local"},
                            ),
                        ],
                    )
                    conv.updated_at = func.now()
                    await db.commit()
                    return
            connected = await microsoft_connected(db, principal_id)
            facts = await list_facts(db, principal_id, PROMPT_FACTS)
            memory_text = knowledge_block(facts)
            memory_hash = knowledge_hash(memory_text)
            last_user = await db.scalar(
                select(ConversationMessage)
                .where(
                    ConversationMessage.conversation_id == conv.id,
                    ConversationMessage.role == "user",
                    ConversationMessage.visible.is_(True),
                )
                .order_by(ConversationMessage.id.desc())
                .limit(1)
            )
            # Send memory only when it changed since this conversation last saw it.
            memory_seen = (
                last_user is not None
                and (last_user.meta or {}).get("knowledge_hash") == memory_hash
            )
            situation = await build_situation(db, redis, principal_id, microsoft=connected)
            situation_body = situation_text(situation)
            situation_hash = knowledge_hash(situation_body)
            # Like memory: send the situation only when it changed since this conversation's
            # last message (it costs tokens on every turn otherwise).
            situation_seen = (
                last_user is not None
                and (last_user.meta or {}).get("situation_hash") == situation_hash
            )
            async with delegated_graph_client(db, principal_id) as graph:
                ctx = ToolContext(
                    db=db,
                    principal=principal,
                    embedder=get_embedder(),
                    ceo_texts=ceo_texts,
                    graph=graph,
                    conversation_id=conv.id,
                    microsoft_connected=connected,
                    knowledge=None if memory_seen else memory_text,
                    knowledge_hash=memory_hash,
                    situation=None if situation_seen else situation_body,
                    situation_hash=situation_hash,
                    redis=redis,
                    enqueue_task=enqueue_task,
                )
                if card_data:
                    block = home_cards.context_block(card_data)
                    ctx.situation = f"{ctx.situation}\n\n{block}" if ctx.situation else block
                if decision.tier == "light":
                    # Small, fast model; no tools, no situation block.
                    ctx.situation = None
                    agent = ChatAgent(
                        llm,
                        settings,
                        [],
                        model=settings.light_model,
                        effort="low",
                        web_tools=False,
                        max_tokens=4_000,
                        system=light_system_prompt(principal),
                    )
                else:
                    tools = (
                        trim_tools(tools_for(CHAT_TOOLS, connected), situation, bool(attachments))
                        if provider.tools
                        else []
                    )
                    agent = ChatAgent(
                        llm,
                        settings,
                        tools,
                        model=chosen,
                        effort=settings.deep_effort
                        if decision.tier == "deep"
                        else settings.chat_effort,
                        # Haiku can't use the web search/fetch tool versions the agent sends;
                        # a model endpoint has no server-side web tools at all.
                        web_tools=False
                        if provider.is_endpoint or (chosen and "haiku" in chosen)
                        else None,
                    )
                yield _sse(
                    "route",
                    {
                        "tier": decision.tier,
                        "model": provider.label
                        if provider.is_endpoint
                        else settings.light_model
                        if decision.tier == "light"
                        else (chosen or settings.anthropic_model),
                    },
                )
                try:
                    async for event in agent.run(
                        ctx, history, body.message, records, attachments=attachments
                    ):
                        if event.type == "done":
                            final = next(
                                (r for r in reversed(records) if r.role == "assistant"), None
                            )
                            if final is not None:
                                final.meta["citations"] = event.data["citations"]
                        yield _sse(event.type, event.data)
                except Exception:
                    # Never end the stream silently: the person sees a clear message and the
                    # turn so far is still saved below.
                    log.exception("chat turn failed", extra={"tier": decision.tier})
                    yield _sse(
                        "error",
                        {"message": "Something went wrong while answering. Please try again."},
                    )
                finally:
                    if cards and records and records[0].role == "user":
                        records[0].meta["cards"] = cards
                    if answer_key is not None and (answer := _reusable(records)):
                        try:
                            await redis.set(answer_key, answer, ex=ANSWER_TTL)
                        except Exception:  # noqa: BLE001 - reuse is an optimisation
                            log.warning("home answer not stored", exc_info=True)
                    for r in records:
                        if r.role == "assistant":
                            r.meta["tier"] = decision.tier
                            # Whose key paid (the monthly allowance counts only the org's).
                            r.meta["provider"] = provider.kind
                    # Persist whatever was produced, even if the client disconnected mid-stream.
                    await conversations.persist(db, conv.id, records)
                    conv.updated_at = func.now()
                    await db.commit()
                    # One conversation across devices: the person's other open apps refresh it.
                    try:
                        await publish_user(
                            redis,
                            principal_id,
                            "conversation.updated",
                            {"conversation_id": str(conv.id), "client_id": body.client_id},
                        )
                    except Exception:  # noqa: BLE001 - live sync is best effort
                        log.warning("conversation.updated not published", exc_info=True)

    return StreamingResponse(
        with_keepalive(stream()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations")
async def list_conversations(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    rows = await db.scalars(
        select(Conversation)
        .where(
            Conversation.principal_id == session.principal_uuid,
            # Background tasks keep their own working conversation; those live under Tasks.
            Conversation.id.not_in(
                select(Task.conversation_id).where(Task.conversation_id.is_not(None))
            ),
        )
        .order_by(Conversation.updated_at.desc())
        .limit(100)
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
        notice = r.meta.get("kind") == "notice"
        previous = messages[-1] if messages else None
        if notice:
            # Proactive task updates stay separate bubbles (see app.agent.followups).
            messages.append(
                {
                    "role": "assistant",
                    "text": text,
                    "citations": {},
                    "kind": "notice",
                    "task_id": r.meta.get("task_id"),
                }
            )
        elif (
            r.role == "assistant"
            and previous is not None
            and previous["role"] == "assistant"
            and previous.get("kind") != "notice"
        ):
            previous["text"] += text
            previous["citations"].update(r.meta.get("citations") or {})
        else:
            item: dict[str, Any] = {
                "role": r.role,
                "text": text,
                "citations": dict(r.meta.get("citations") or {}),
            }
            if r.meta.get("attachments"):
                item["attachments"] = r.meta["attachments"]
            if r.meta.get("cards"):
                item["cards"] = r.meta["cards"]
            messages.append(item)
    for m in messages:
        used = set(_CITATION.findall(m["text"]))
        m["citations"] = {k: v for k, v in m["citations"].items() if k in used}
    return {"id": str(conv.id), "title": conv.title, "messages": messages}


class ConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


async def _owned_conversation(
    db: Any, principal_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conv = await db.get(Conversation, conversation_id)
    if conv is None or conv.principal_id != principal_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return conv


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: uuid.UUID, body: ConversationPatch, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    conv = await _owned_conversation(db, session.principal_uuid, conversation_id)
    conv.title = body.title.strip()
    await db.commit()
    return {"id": str(conv.id), "title": conv.title}


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, str]:
    """Delete a conversation and its messages. Tasks and documents it produced are kept."""
    conv = await _owned_conversation(db, session.principal_uuid, conversation_id)
    if await db.scalar(select(Task.id).where(Task.conversation_id == conv.id).limit(1)):
        raise HTTPException(status.HTTP_409_CONFLICT, "this is a task's working log; see Tasks")
    # Its AI cost stays in usage and monthly limits; only the content goes (2026-12-21).
    await keep_conversations(db, [conv.id], "chat_deleted")
    await db.execute(
        sa_delete(ConversationMessage).where(ConversationMessage.conversation_id == conv.id)
    )
    await db.delete(conv)
    await db.commit()
    return {"status": "deleted"}


def local_now(tz: str | None) -> datetime:
    try:
        return datetime.now(ZoneInfo(tz or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        return datetime.now(ZoneInfo("UTC"))


_DEVICE_TOOLS = {"start_task", "control_task"}
_LIBRARY_TOOLS = {"search_documents", "read_document"}


def trim_tools(tools: list[Any], situation: dict[str, Any], attachments: bool) -> list[Any]:
    """Offer only tools that can do something right now: every tool schema costs tokens on
    each request. Task tools need a paired device; library tools need documents."""
    has_device = bool(situation.get("devices"))
    has_docs = bool((situation.get("documents") or {}).get("count")) or attachments
    return [
        t
        for t in tools
        if (t.name not in _DEVICE_TOOLS or has_device)
        and (t.name not in _LIBRARY_TOOLS or has_docs)
    ]
