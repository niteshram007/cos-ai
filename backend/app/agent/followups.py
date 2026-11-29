"""Proactive follow-ups: report a background task's outcome into the conversation it came from.

The update is stored as a visible assistant "notice" (shown in the thread, pushed live to an
open page) but kept out of the model's replayed history; the model learns the outcome from the
situation block on the next turn instead, which keeps message roles strictly alternating.
"""

from __future__ import annotations

from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation, ConversationMessage, Task
from app.realtime.bus import publish_user
from app.taskengine import state as S

NOTICE = "notice"


def notice_text(task: Task) -> str | None:
    summary = ((task.result or {}).get("summary") or "").strip()
    if task.state == S.COMPLETED:
        return f"**Done: {task.title}**" + (f"\n\n{summary}" if summary else "")
    if task.state == S.FAILED:
        reason = task.error or "it failed"
        return f"**{task.title}** didn't finish: {reason}. Say the word and I'll retry."
    if task.state == S.AWAITING_APPROVAL:
        return (
            f"**{task.title}** is waiting for your approval before the next step. "
            "Review it in Approvals."
        )
    if task.state == S.PAUSED:
        return f"**{task.title}** is paused" + (
            f": {task.paused_reason}." if task.paused_reason else "."
        )
    if task.state == S.REJECTED:
        return f"I stopped **{task.title}** because the step was rejected."
    return None


async def report_back(db: AsyncSession, redis: Redis | None, task: Task) -> None:
    if task.origin_conversation_id is None:
        return
    text = notice_text(task)
    if text is None:
        return
    conv = await db.get(Conversation, task.origin_conversation_id)
    if conv is None or conv.principal_id != task.principal_id:
        return
    meta: dict[str, Any] = {
        "text": text,
        "kind": NOTICE,
        "task_id": str(task.id),
        "state": task.state,
    }
    db.add(
        ConversationMessage(
            conversation_id=conv.id,
            role="assistant",
            content=[{"type": "text", "text": text}],
            visible=True,
            meta=meta,
        )
    )
    conv.updated_at = func.now()
    if redis is not None:
        await publish_user(
            redis,
            task.principal_id,
            "conversation.notice",
            {
                "conversation_id": str(conv.id),
                "text": text,
                "task_id": str(task.id),
                "state": task.state,
            },
        )
