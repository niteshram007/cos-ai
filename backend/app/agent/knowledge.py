"""Long-term memory: durable facts the agent learns about the principal.

The agent saves facts with the `remember` tool during conversation (preferences, people,
projects, goals). Every turn it sees the most relevant facts in a system block after the cached
instructions, so it "knows" the person across conversations. People can review, edit, pin and
delete facts on the Memory page.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools.registry import Tool, ToolContext, ToolInputError
from app.db.models import KnowledgeFact

CATEGORIES = ("preference", "person", "project", "goal", "fact")
Category = Literal["preference", "person", "project", "goal", "fact"]
MAX_FACTS = 400  # per principal
PROMPT_FACTS = 80  # shown to the agent each turn
_SPACE = re.compile(r"\s+")


def clean(text: str) -> str:
    return _SPACE.sub(" ", text).strip()[:500]


async def list_facts(
    db: AsyncSession, principal_id: uuid.UUID, limit: int | None = None
) -> list[KnowledgeFact]:
    stmt = (
        select(KnowledgeFact)
        .where(KnowledgeFact.principal_id == principal_id)
        .order_by(KnowledgeFact.pinned.desc(), KnowledgeFact.updated_at.desc())
    )
    if limit:
        stmt = stmt.limit(limit)
    return list(await db.scalars(stmt))


async def add_fact(
    db: AsyncSession,
    principal_id: uuid.UUID,
    content: str,
    category: str = "fact",
    *,
    source: str = "agent",
    conversation_id: uuid.UUID | None = None,
    pinned: bool = False,
) -> tuple[KnowledgeFact, bool]:
    """Returns (fact, created). An identical fact (any case) is refreshed, not duplicated."""
    text = clean(content)
    if not text:
        raise ValueError("empty fact")
    if category not in CATEGORIES:
        category = "fact"
    existing = await db.scalar(
        select(KnowledgeFact).where(
            KnowledgeFact.principal_id == principal_id,
            func.lower(KnowledgeFact.content) == text.lower(),
        )
    )
    if existing is not None:
        existing.updated_at = func.now()
        existing.category = category
        return existing, False
    count = int(
        await db.scalar(
            select(func.count())
            .select_from(KnowledgeFact)
            .where(KnowledgeFact.principal_id == principal_id)
        )
        or 0
    )
    if count >= MAX_FACTS:
        # Make room: drop the oldest unpinned fact.
        oldest = await db.scalar(
            select(KnowledgeFact)
            .where(KnowledgeFact.principal_id == principal_id, KnowledgeFact.pinned.is_(False))
            .order_by(KnowledgeFact.updated_at)
            .limit(1)
        )
        if oldest is None:
            raise ValueError("memory is full of pinned facts")
        await db.delete(oldest)
    fact = KnowledgeFact(
        id=uuid.uuid4(),
        principal_id=principal_id,
        content=text,
        category=category,
        source=source,
        conversation_id=conversation_id,
        pinned=pinned,
    )
    db.add(fact)
    await db.flush()
    return fact, True


def fact_view(f: KnowledgeFact) -> dict[str, Any]:
    return {
        "id": str(f.id),
        "category": f.category,
        "content": f.content,
        "source": f.source,
        "pinned": f.pinned,
        "conversation_id": str(f.conversation_id) if f.conversation_id else None,
        "created_at": f.created_at.isoformat() if f.created_at else None,
        "updated_at": f.updated_at.isoformat() if f.updated_at else None,
    }


def knowledge_block(facts: list[KnowledgeFact]) -> str:
    """System-prompt block. Stable between turns unless memory changes (keeps cache hits)."""
    if not facts:
        return (
            "## What you know about the user\n"
            "Nothing yet. As you learn durable facts (preferences, people, projects, goals), "
            "save them with the `remember` tool."
        )
    lines = ["## What you know about the user (long-term memory; ids in brackets)"]
    for cat in CATEGORIES:
        group = [f for f in facts if f.category == cat]
        if group:
            lines.append(f"{cat.capitalize()}s:" if cat != "fact" else "Other facts:")
            lines.extend(f"- [{f.id}] {f.content}" for f in group)
    lines.append(
        "Use this knowledge naturally. If something here is outdated or wrong, fix it with "
        "`update_memory` or `forget`."
    )
    return "\n".join(lines)


# --- tools -----------------------------------------------------------------------------
class RememberIn(BaseModel):
    content: str = Field(
        min_length=3,
        max_length=500,
        description="One self-contained fact in third person, e.g. 'Prefers meetings after 10am'.",
    )
    category: Category = "fact"


class UpdateIn(BaseModel):
    fact_id: str
    content: str = Field(min_length=3, max_length=500)


class ForgetIn(BaseModel):
    fact_id: str


async def _owned(ctx: ToolContext, fact_id: str) -> KnowledgeFact:
    try:
        fid = uuid.UUID(fact_id)
    except ValueError as exc:
        raise ToolInputError("unknown fact id") from exc
    fact = await ctx.db.get(KnowledgeFact, fid)
    if fact is None or fact.principal_id != ctx.principal.id:
        raise ToolInputError("unknown fact id")
    return fact


async def _remember(ctx: ToolContext, body: RememberIn) -> dict[str, Any]:
    try:
        fact, created = await add_fact(
            ctx.db,
            ctx.principal.id,
            body.content,
            body.category,
            conversation_id=ctx.conversation_id,
        )
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc
    ctx.events.append(("memory", {"action": "saved", "content": fact.content}))
    return {"status": "saved" if created else "already_known", "id": str(fact.id)}


async def _update(ctx: ToolContext, body: UpdateIn) -> dict[str, Any]:
    fact = await _owned(ctx, body.fact_id)
    fact.content = clean(body.content)
    ctx.events.append(("memory", {"action": "updated", "content": fact.content}))
    return {"status": "updated", "id": str(fact.id)}


async def _forget(ctx: ToolContext, body: ForgetIn) -> dict[str, Any]:
    fact = await _owned(ctx, body.fact_id)
    content = fact.content
    await ctx.db.delete(fact)
    ctx.events.append(("memory", {"action": "forgotten", "content": content}))
    return {"status": "forgotten"}


KNOWLEDGE_TOOLS: list[Tool] = [
    Tool(
        name="remember",
        description=(
            "Save a durable fact about the user to long-term memory: a preference, a person and "
            "their role, a project, a goal, or another fact worth knowing next time. Save only "
            "things likely to stay true and useful; not one-off requests or secrets (never "
            "passwords, keys, card or account numbers)."
        ),
        input_model=RememberIn,
        handler=_remember,
        risk_level="read",
        side_effect_scope="internal",
    ),
    Tool(
        name="update_memory",
        description="Correct a fact in long-term memory (use the id shown in your memory).",
        input_model=UpdateIn,
        handler=_update,
        risk_level="read",
        side_effect_scope="internal",
    ),
    Tool(
        name="forget",
        description="Delete a fact from long-term memory when it is wrong or the user asks.",
        input_model=ForgetIn,
        handler=_forget,
        risk_level="read",
        side_effect_scope="internal",
    ),
]


def knowledge_hash(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:16]
