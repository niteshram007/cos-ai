"""Runs a task through the state machine: plan → (approval) → execute with the agent → outcome.

One runner per task at a time (Redis lock). Safe to re-enqueue: it always re-reads the task
state and does only what that state allows.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.actions.service import propose
from app.actions.tools import ACTION_TOOLS
from app.agent import conversations
from app.agent.capabilities import microsoft_connected, tools_for
from app.agent.followups import report_back
from app.agent.knowledge import KNOWLEDGE_TOOLS, PROMPT_FACTS, knowledge_block, list_facts
from app.agent.pricing import cost
from app.agent.runtime import ChatAgent, TurnRecord
from app.agent.tools.memory_tools import MEMORY_TOOLS
from app.agent.tools.registry import Tool, ToolContext
from app.connectors.microsoft.factory import delegated_graph_client
from app.core.config import get_settings
from app.db.models import (
    Conversation,
    ConversationMessage,
    Device,
    Principal,
    Task,
    TaskEvent,
    TaskStep,
)
from app.documents.tools import DOCUMENT_TOOLS
from app.ingestion.embeddings import get_embedder
from app.intelligence.llm import LLMClient, LLMError, structured_call
from app.intelligence.notify import notify
from app.realtime.bus import publish_user
from app.taskengine import state as S
from app.taskengine.device_tools import DeviceBridge, device_tools
from app.taskengine.service import Enqueue, TaskService, control_key

log = logging.getLogger(__name__)

RUN_LOCK_SECONDS = 30 * 60
AUTO_RETRY_COUNTDOWN = 30


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanStep(_Model):
    description: str
    tool_hint: str | None = Field(description="Main tool or system involved, if obvious.")


class TaskPlan(_Model):
    summary: str = Field(description="One or two sentences: what will be done.")
    steps: list[PlanStep] = Field(description="1 to 8 concrete steps.")
    needs_ceo_confirmation: bool = Field(
        description="True if the task sends anything outside the organisation, spends money, "
        "deletes data, acts irreversibly, or the goal is ambiguous."
    )
    risk_notes: list[str]


PLAN_SYSTEM = """You plan tasks for a CEO's AI Chief of Staff. The agent can search and read \
the CEO's email, calendar, Teams and meeting transcripts; draft emails; and propose \
approval-gated actions (send email, reply, respond to invitations, schedule meetings, post in \
Teams).{device} Break the goal into 1-8 concrete steps the agent can perform with those \
capabilities. Do not plan steps the agent cannot do; note them as risks instead."""


def _device_note(device: Device | None) -> str:
    if device is None:
        return ""
    names = [
        t.get("name")
        for t in (device.capabilities or {}).get("tools", [])
        if t.get("risk_level") == "read"
    ]
    available = ", ".join(n for n in names if n) or "none yet"
    return (
        f" It can also use read-only tools on the CEO's {device.platform} device "
        f"'{device.name}': {available}."
    )


async def plan_task(llm: LLMClient, task: Task, device: Device | None) -> TaskPlan:
    return await structured_call(
        llm,
        system=PLAN_SYSTEM.format(device=_device_note(device)),
        user=f"Task goal from the CEO:\n{task.goal}",
        output=TaskPlan,
        effort=get_settings().chat_effort,
        max_tokens=8_000,
        route="task_plan",
    )


def _first_message(task: Task) -> str:
    plan = task.plan or {}
    steps = "\n".join(f"{i + 1}. {s['description']}" for i, s in enumerate(plan.get("steps", [])))
    return (
        f"Task from the CEO: {task.goal}\n\nPlan:\n{steps or '(none)'}\n\n"
        "Carry out the task with your tools. Actions that need approval will be queued; say so "
        "and stop there. When finished, reply with a short summary of what you did and anything "
        "the CEO still needs to do."
    )


async def _continue_message(db: AsyncSession, task: Task) -> str:
    last = await db.scalar(
        select(TaskEvent)
        .where(
            TaskEvent.task_id == task.id,
            TaskEvent.type.in_(["approval_decided", "resume_requested"]),
        )
        .order_by(TaskEvent.id.desc())
        .limit(1)
    )
    if last is not None and last.type == "approval_decided":
        d = last.data
        result = f" Result: {d['result']}" if d.get("result") else ""
        return (
            f"[Task update] The CEO's decision on the {d.get('tool')} approval: {d.get('status')}."
            f"{result} Continue the task from where you stopped."
        )
    return "[Task update] The task was resumed. Continue from where you stopped."


async def run_task(
    db: AsyncSession,
    redis: Redis,
    llm: LLMClient,
    task_id: uuid.UUID,
    enqueue: Enqueue | None,
) -> str:
    lock = f"taskrun:{task_id}"
    if not await redis.set(lock, "1", nx=True, ex=RUN_LOCK_SECONDS):
        return "busy"
    try:
        return await _run(db, redis, llm, task_id, enqueue)
    except S.IllegalTransition:
        # The state moved under us (cancelled/paused via the API or another surface): stop.
        await db.rollback()
        current = await db.get(Task, task_id, populate_existing=True)
        return current.state if current else "missing"
    finally:
        await redis.delete(lock)


async def _run(
    db: AsyncSession, redis: Redis, llm: LLMClient, task_id: uuid.UUID, enqueue: Enqueue | None
) -> str:
    svc = TaskService(db, redis, enqueue)
    task = await db.get(Task, task_id, populate_existing=True)  # never trust a cached copy
    if task is None:
        return "missing"
    principal = await db.get(Principal, task.principal_id)
    assert principal is not None
    device = await db.get(Device, task.device_id) if task.device_id else None
    if device is not None and device.status != "active":
        device = None

    # --- planning -------------------------------------------------------------------
    if task.state == S.CREATED:
        task = await svc.transition(task, S.PLANNING)
        await svc.commit()
        try:
            plan = await plan_task(llm, task, device)
        except LLMError as exc:
            task = await svc.transition(task, S.FAILED, error=f"planning failed: {exc}")
            await svc.commit()
            return task.state
        task = await svc.lock(task.id)
        task.plan = plan.model_dump()
        await svc.add_step(task, kind="plan", step_state="done", summary=plan.summary)
        if task.autonomy == "ask_plan" or plan.needs_ceo_confirmation:
            approval = await propose(
                db,
                principal,
                tool="task_plan",
                payload={"title": task.title, "goal": task.goal[:4000], "plan": task.plan},
                summary=f"Approve plan: {task.title}"[:500],
                rationale=plan.summary,
                warnings=plan.risk_notes,
                source_item_ids=[],
                conversation_id=None,
                task_id=task.id,
            )
            await svc.add_step(
                task,
                kind="approval",
                step_state="awaiting_approval",
                summary="Plan sign-off",
                approval_id=approval.id,
            )
            task = await svc.transition(task, S.AWAITING_APPROVAL, reason="plan needs sign-off")
            await svc.commit()
            await publish_user(
                redis,
                task.principal_id,
                "approval.created",
                {"id": str(approval.id), "task_id": str(task.id)},
            )
            return task.state
        task = await svc.transition(task, S.READY)
        await svc.commit()

    control = await redis.get(control_key(task.id))
    if control == "pause" and task.state == S.READY:
        task = await svc.transition(task, S.PAUSED, reason="paused before start")
        await svc.commit()
        return task.state
    if task.state not in S.RUNNABLE:
        return task.state
    if task.state == S.PAUSED and control == "pause":
        return task.state  # still paused; resume clears the flag first

    task = await svc.transition(task, S.RUNNING)
    await svc.commit()
    return await _execute(db, redis, llm, svc, task, principal, device)


async def ceo_texts(db: AsyncSession, task: Task) -> list[str]:
    """What the CEO actually typed, for recipient verification. A goal typed into the tasks
    API is the CEO's own text; a goal from chat is written by the model (which may have read
    injected text), so only the user messages of the originating conversation count."""
    if task.origin == "api":
        return [task.goal]
    if task.origin != "chat" or task.origin_conversation_id is None:
        return []
    rows = await db.scalars(
        select(ConversationMessage)
        .where(
            ConversationMessage.conversation_id == task.origin_conversation_id,
            ConversationMessage.role == "user",
            ConversationMessage.visible.is_(True),
        )
        .order_by(ConversationMessage.id)
    )
    return [
        str(m.meta["text"])
        for m in rows
        if isinstance(m.meta, dict) and isinstance(m.meta.get("text"), str)
    ]


def records_cost(records: list[TurnRecord]) -> float:
    """Estimated spend of the model calls in `records` (agent/pricing.py)."""
    return sum(
        cost((r.meta or {}).get("model"), (r.meta or {}).get("usage"))
        for r in records
        if r.role == "assistant"
    )


async def _execute(
    db: AsyncSession,
    redis: Redis,
    llm: LLMClient,
    svc: TaskService,
    task: Task,
    principal: Principal,
    device: Device | None,
) -> str:
    settings = get_settings()
    budget = task.budget or {}
    usage = dict(task.usage or {"steps": 0, "tokens": 0})
    max_steps = int(budget.get("max_steps", 25))
    max_cost = float(budget.get("max_cost_usd", settings.task_max_cost_usd))
    spent_before = float(usage.get("cost_usd", 0.0))
    deadline = time.monotonic() + int(budget.get("max_seconds", 1800))

    if task.conversation_id is None:
        conv = Conversation(principal_id=principal.id, title=f"Task: {task.title}"[:256])
        db.add(conv)
        await db.flush()
        task.conversation_id = conv.id
        await db.commit()
    history = await conversations.load_history(db, task.conversation_id)
    message = _first_message(task) if not history else await _continue_message(db, task)

    connected = await microsoft_connected(db, principal.id)
    tools: list[Tool] = tools_for(
        [*MEMORY_TOOLS, *ACTION_TOOLS, *KNOWLEDGE_TOOLS, *DOCUMENT_TOOLS], connected
    )
    knowledge = knowledge_block(await list_facts(db, principal.id, PROMPT_FACTS))
    bridge = DeviceBridge(device, redis, task.id) if device is not None else None
    if bridge is not None:
        tools += device_tools(bridge)

    async def should_stop() -> str | None:
        ctl = await redis.get(control_key(task.id))
        if ctl in ("pause", "cancel"):
            return ctl
        if usage["steps"] >= max_steps:
            return "step budget reached"
        if time.monotonic() > deadline:
            return "time budget reached"
        if spent_before + records_cost(records) >= max_cost:
            return "cost budget reached"
        return None

    records: list[TurnRecord] = []
    open_steps: list[TaskStep] = []
    awaiting: list[uuid.UUID] = []
    final_text, error_message, stop_reason = "", None, None
    async with delegated_graph_client(db, principal.id) as graph:
        ctx = ToolContext(
            db=db,
            principal=principal,
            embedder=get_embedder(),
            ceo_texts=await ceo_texts(db, task),
            graph=graph,
            conversation_id=task.conversation_id,
            task_id=task.id,
            microsoft_connected=connected,
            # Tasks continue one conversation: memory goes in its first message only.
            knowledge=knowledge if not history else None,
        )
        if bridge is not None and bridge.computer_available:

            async def computer(member: str, params: dict[str, Any]) -> list[dict[str, Any]]:
                assert bridge is not None
                return await bridge.computer(ctx, member, params)

            ctx.computer = computer
        agent = ChatAgent(llm, settings, tools)
        remaining = max(1, min(15, max_steps - usage["steps"] + 1))
        async for ev in agent.run(
            ctx, history, message, records, max_iterations=remaining, should_stop=should_stop
        ):
            if ev.type == "tool_start":
                open_steps.append(await svc.add_step(task, kind="tool", tool=ev.data.get("name")))
                await svc.commit()
            elif ev.type == "tool_end" and open_steps:
                step = open_steps.pop(0)
                usage["steps"] += 1
                await svc.finish_step(task, step, summary=f"Used {step.tool}")
                await svc.commit()
            elif ev.type == "approval":
                approval_id = uuid.UUID(ev.data["id"])
                awaiting.append(approval_id)
                await svc.add_step(
                    task,
                    kind="approval",
                    tool=ev.data.get("tool"),
                    step_state="awaiting_approval",
                    summary=ev.data.get("summary"),
                    approval_id=approval_id,
                )
                await svc.commit()
                await publish_user(
                    redis,
                    principal.id,
                    "approval.created",
                    {"id": str(approval_id), "task_id": str(task.id)},
                )
            elif ev.type == "text":
                final_text += ev.data.get("text", "")
                await svc.event(task, "progress", {"text": ev.data.get("text", "")[:2000]})
            elif ev.type == "error":
                error_message = ev.data.get("message")
            elif ev.type == "stopped":
                stop_reason = ev.data.get("reason")

    await conversations.persist(db, task.conversation_id, records)
    for r in records:
        u = (r.meta or {}).get("usage") or {}
        usage["tokens"] += int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)
    usage["cost_usd"] = round(spent_before + records_cost(records), 4)

    task = await svc.lock(task.id)
    task.usage = usage
    if task.state != S.RUNNING:  # paused or cancelled while we were running
        await svc.commit()
        return task.state
    if awaiting:
        task = await svc.transition(task, S.AWAITING_APPROVAL, reason="step needs approval")
        await notify(
            db,
            principal.id,
            kind="approval",
            title=f"Needs your OK: {task.title}"[:300],
            body="A step of this task is waiting for your approval.",
            link=f"/app/chat?c={task.origin_conversation_id}"
            if task.origin_conversation_id
            else "/app/chat",
            dedupe_key=f"taskapproval:{task.id}:{len(awaiting)}:{task.attempts}",
        )
    elif stop_reason:
        task = await svc.transition(task, S.PAUSED, reason=stop_reason)
    elif error_message:
        task.attempts += 1
        task = await svc.transition(task, S.FAILED, error=error_message)
        if task.attempts >= task.max_attempts:
            await notify(
                db,
                principal.id,
                kind="task_failed",
                title=f"Task didn't finish: {task.title}"[:300],
                body=(error_message or "")[:300] or None,
                link=f"/app/tasks/{task.id}",
                dedupe_key=f"taskfailed:{task.id}",
            )
        if task.attempts < task.max_attempts:
            task = await svc.transition(task, S.RETRY, reason="automatic retry")
            await svc.commit()
            await svc.enqueue(task.id, AUTO_RETRY_COUNTDOWN)
            return task.state
    else:
        task.result = {"summary": final_text.strip()[-4000:]}
        task = await svc.transition(task, S.COMPLETED)
        await notify(
            db,
            principal.id,
            kind="task_completed",
            title=f"Task done: {task.title}"[:300],
            body=(final_text.strip()[:400] or None),
            link=f"/app/tasks/{task.id}",
            dedupe_key=f"taskdone:{task.id}",
        )
    await report_back(db, redis, task)
    await svc.commit()
    return task.state
