"""Tools that let the agent act from conversation: start work on the user's paired computer,
check on it, and pause/resume/cancel it. Each task runs in the background through the task
engine (with its own budget, approvals and device-side permission checks) and reports back
into the conversation that started it.

A task that targets a device always waits for the CEO's sign-off on its plan (the task
engine's "task_plan" approval) before it touches the computer: the goal is written by the
model, which may have read injected text (emails, web pages)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.tools.registry import Tool, ToolContext, ToolInputError
from app.db.models import Device, Task
from app.realtime.bus import is_online
from app.taskengine.service import TaskError, TaskService
from app.taskengine.views import task_view


class StartTaskIn(BaseModel):
    goal: str = Field(
        min_length=5,
        max_length=4000,
        description=(
            "Complete, self-contained instructions for the background worker: what to do, where, "
            "what 'done' looks like, and anything from this conversation it needs to know."
        ),
    )
    title: str | None = Field(default=None, max_length=120, description="Short label, 3-8 words.")
    device_id: str | None = Field(
        default=None,
        description=(
            "Paired device to work on (id from the situation). "
            "Omit for work that needs no computer."
        ),
    )


class TaskStatusIn(BaseModel):
    task_id: str | None = Field(default=None, description="Omit to list recent tasks.")


class ControlTaskIn(BaseModel):
    task_id: str
    action: Literal["pause", "resume", "cancel", "retry"]


def _svc(ctx: ToolContext) -> TaskService:
    if ctx.redis is None or ctx.enqueue_task is None:
        raise ToolInputError("tasks are not available in this context")
    return TaskService(ctx.db, ctx.redis, ctx.enqueue_task)


def _uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise ToolInputError(f"unknown {what} id") from exc


async def _start(ctx: ToolContext, body: StartTaskIn) -> dict[str, Any]:
    svc = _svc(ctx)
    device_id = _uuid(body.device_id, "device") if body.device_id else None
    online = None
    if device_id is not None:
        device = await ctx.db.get(Device, device_id)
        if device is None or device.principal_id != ctx.principal.id or device.status != "active":
            raise ToolInputError("unknown or revoked device")
        online = await is_online(ctx.redis, device_id)  # type: ignore[arg-type]
    try:
        task = await svc.create(
            ctx.principal.id,
            goal=body.goal,
            title=body.title,
            device_id=device_id,
            # Device work never starts on the model's word alone: the CEO approves the plan.
            autonomy="ask_plan" if device_id is not None else "auto",
            origin="chat",
            origin_conversation_id=ctx.conversation_id,
        )
    except TaskError as exc:
        raise ToolInputError(exc.message) from exc
    view = task_view(task)
    ctx.events.append(("task", view))
    return {
        "status": "started",
        "task_id": view["id"],
        "title": view["title"],
        "device_online": online,
        "needs_approval": device_id is not None,
        "note": "Runs in the background; you'll be told in this conversation when it finishes."
        + (
            " Before it touches the computer, the user must approve its plan in Approvals."
            if device_id is not None
            else ""
        )
        + (
            ""
            if online in (None, True)
            else " The device is offline: it will start when the app connects."
        ),
    }


async def _status(ctx: ToolContext, body: TaskStatusIn) -> dict[str, Any]:
    if body.task_id:
        task = await ctx.db.get(Task, _uuid(body.task_id, "task"))
        if task is None or task.principal_id != ctx.principal.id:
            raise ToolInputError("unknown task id")
        return task_view(task)
    rows = await ctx.db.scalars(
        select(Task)
        .where(Task.principal_id == ctx.principal.id)
        .order_by(Task.updated_at.desc())
        .limit(10)
    )
    return {
        "tasks": [
            {
                k: v
                for k, v in task_view(t).items()
                if k in ("id", "title", "state", "result", "error", "updated_at")
            }
            for t in rows
        ]
    }


async def _control(ctx: ToolContext, body: ControlTaskIn) -> dict[str, Any]:
    svc = _svc(ctx)
    task_id = _uuid(body.task_id, "task")
    handler = {"pause": svc.pause, "resume": svc.resume, "cancel": svc.cancel, "retry": svc.retry}[
        body.action
    ]
    try:
        task = await handler(task_id, ctx.principal.id)
    except TaskError as exc:
        raise ToolInputError(exc.message) from exc
    view = task_view(task)
    ctx.events.append(("task", view))
    return {"status": "ok", "state": view["state"]}


TASK_TOOLS: list[Tool] = [
    Tool(
        name="start_task",
        description=(
            "Start autonomous background work, usually on the user's paired computer (files, "
            "documents, browser, apps, screen control). Use it when the user asks you to DO "
            "something that takes several steps or needs their computer. Write a thorough goal. "
            "Work on a computer starts only after the user approves the plan in Approvals; "
            "device actions that need permission will also ask there."
        ),
        input_model=StartTaskIn,
        handler=_start,
        risk_level="draft",
        side_effect_scope="internal",
    ),
    Tool(
        name="task_status",
        description="Check one task's progress and result, or list recent tasks.",
        input_model=TaskStatusIn,
        handler=_status,
    ),
    Tool(
        name="control_task",
        description="Pause, resume, cancel or retry a task when the user asks.",
        input_model=ControlTaskIn,
        handler=_control,
        risk_level="draft",
        side_effect_scope="internal",
    ),
]
