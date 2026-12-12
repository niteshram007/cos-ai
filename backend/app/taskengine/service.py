"""Task service: create tasks, apply transitions (locked, audited, published), control
(pause / resume / cancel / retry / stop-all) and react to approval decisions.

Every transition:
1. locks the task row (SELECT … FOR UPDATE) and validates it against `state.ALLOWED`;
2. appends a `task_events` row and an audit entry;
3. after commit, publishes `task.updated` and `task.event` to every surface of the principal.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.writer import write_audit
from app.core.config import get_settings
from app.db.models import Approval, Device, Task, TaskEvent, TaskStep
from app.realtime.bus import is_online, publish_device, publish_user
from app.taskengine import state as S
from app.taskengine.views import event_view, step_view, task_view

log = logging.getLogger(__name__)

# (task_id, countdown_seconds) -> None: schedule the runner (Celery in production).
Enqueue = Callable[[uuid.UUID, int], Awaitable[None]]

DEFAULT_BUDGET = {"max_steps": 25, "max_seconds": 1800}
AUTONOMY = {"auto", "ask_plan"}


def extended_budget(budget: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    """Resuming a task that ran out of budget is the person agreeing to spend more: one more
    default allowance of steps and spend on top of what it has used."""
    out = dict(budget)
    out["max_steps"] = int(usage.get("steps", 0)) + DEFAULT_BUDGET["max_steps"]
    out["max_cost_usd"] = round(
        float(usage.get("cost_usd", 0.0)) + get_settings().task_max_cost_usd, 2
    )
    return out


class TaskError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def control_key(task_id: uuid.UUID | str) -> str:
    return f"taskctl:{task_id}"


class TaskService:
    def __init__(self, db: AsyncSession, redis: Redis, enqueue: Enqueue | None = None) -> None:
        self.db = db
        self.redis = redis
        self._enqueue = enqueue
        self._outbox: list[tuple[uuid.UUID, str, Any]] = []

    # --- publishing --------------------------------------------------------------
    async def commit(self) -> None:
        """Commit, then publish queued events (never publish uncommitted state)."""
        await self.db.commit()
        outbox, self._outbox = self._outbox, []
        for principal_id, type_, data in outbox:
            await publish_user(self.redis, principal_id, type_, data)

    def _queue(self, principal_id: uuid.UUID, type_: str, data: Any) -> None:
        self._outbox.append((principal_id, type_, data))

    async def event(self, task: Task, type_: str, data: dict[str, Any] | None = None) -> TaskEvent:
        ev = TaskEvent(task_id=task.id, principal_id=task.principal_id, type=type_, data=data or {})
        self.db.add(ev)
        await self.db.flush()
        await self.db.refresh(ev)
        self._queue(
            task.principal_id, "task.event", {"task_id": str(task.id), "event": event_view(ev)}
        )
        return ev

    def touched(self, task: Task) -> None:
        self._queue(task.principal_id, "task.updated", task_view(task))

    async def enqueue(self, task_id: uuid.UUID, countdown: int = 0) -> None:
        if self._enqueue is not None:
            await self._enqueue(task_id, countdown)

    # --- lifecycle ---------------------------------------------------------------
    async def create(
        self,
        principal_id: uuid.UUID,
        *,
        goal: str,
        title: str | None = None,
        device_id: uuid.UUID | None = None,
        autonomy: str = "auto",
        origin: str = "api",
        budget: dict[str, Any] | None = None,
        origin_conversation_id: uuid.UUID | None = None,
    ) -> Task:
        if autonomy not in AUTONOMY:
            raise TaskError(422, "autonomy must be 'auto' or 'ask_plan'")
        if device_id is not None:
            device = await self.db.get(Device, device_id)
            if device is None or device.principal_id != principal_id or device.status != "active":
                raise TaskError(422, "unknown or revoked device")
        task = Task(
            principal_id=principal_id,
            title=(title or goal.strip().splitlines()[0])[:200],
            goal=goal,
            state=S.CREATED,
            origin=origin,
            autonomy=autonomy,
            device_id=device_id,
            origin_conversation_id=origin_conversation_id,
            budget={
                **DEFAULT_BUDGET,
                "max_cost_usd": get_settings().task_max_cost_usd,
                **(budget or {}),
            },
            usage={"steps": 0, "tokens": 0, "cost_usd": 0.0},
        )
        self.db.add(task)
        await self.db.flush()
        await self.event(task, "created", {"goal": goal[:500], "origin": origin})
        await write_audit(
            self.db,
            action="task.created",
            actor_type="user",
            actor_id=str(principal_id),
            principal_id=principal_id,
            target=str(task.id),
            details={"origin": origin, "device_id": str(device_id) if device_id else None},
        )
        await self.db.refresh(task)
        self.touched(task)
        await self.commit()
        await self.enqueue(task.id)
        return task

    async def lock(self, task_id: uuid.UUID, principal_id: uuid.UUID | None = None) -> Task:
        stmt = (
            select(Task)
            .where(Task.id == task_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if principal_id is not None:
            stmt = stmt.where(Task.principal_id == principal_id)
        task = await self.db.scalar(stmt)
        if task is None:
            raise TaskError(404, "task not found")
        return task

    async def transition(
        self, task: Task, to: str, *, reason: str | None = None, error: str | None = None
    ) -> Task:
        task = await self.lock(task.id)  # re-read under lock: the state may have moved
        S.check(task.state, to)
        frm = task.state
        now = datetime.now(timezone.utc)
        task.state = to
        task.updated_at = now
        if to == S.RUNNING and task.started_at is None:
            task.started_at = now
        if to in S.FINISHED:
            task.finished_at = now
        elif frm in S.FINISHED:
            task.finished_at = None  # failed → retry: the task is active again
        if to == S.PAUSED:
            task.paused_reason = reason
        elif to == S.RUNNING:
            task.paused_reason = None
        if error is not None:
            task.error = error[:2000]
        await self.event(task, "state", {"from": frm, "to": to, "reason": reason})
        await write_audit(
            self.db,
            action=f"task.{to}",
            actor_type="system",
            actor_id="task-engine",
            principal_id=task.principal_id,
            target=str(task.id),
            details={"from": frm, "reason": reason},
        )
        self.touched(task)
        return task

    # --- steps -----------------------------------------------------------------------
    async def add_step(
        self,
        task: Task,
        *,
        kind: str,
        tool: str | None = None,
        tool_input: dict[str, Any] | None = None,
        step_state: str = "running",
        summary: str | None = None,
        approval_id: uuid.UUID | None = None,
    ) -> TaskStep:
        index = (
            int(
                await self.db.scalar(
                    select(func.coalesce(func.max(TaskStep.index), -1)).where(
                        TaskStep.task_id == task.id
                    )
                )
            )
            + 1
        )
        step = TaskStep(
            task_id=task.id,
            index=index,
            kind=kind,
            tool=tool,
            input=tool_input,
            state=step_state,
            summary=summary,
            device_id=task.device_id,
            approval_id=approval_id,
        )
        self.db.add(step)
        await self.db.flush()
        await self.db.refresh(step)
        await self.event(task, "step", step_view(step))
        return step

    async def finish_step(
        self,
        task: Task,
        step: TaskStep,
        *,
        step_state: str = "done",
        summary: str | None = None,
        output: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        step.state = step_state
        step.finished_at = datetime.now(timezone.utc)
        if summary is not None:
            step.summary = summary[:1000]
        if output is not None:
            step.output = output
        if error is not None:
            step.error = error[:1000]
        await self.db.flush()
        await self.event(task, "step", step_view(step))

    # --- control -------------------------------------------------------------------
    async def pause(
        self, task_id: uuid.UUID, principal_id: uuid.UUID, reason: str = "paused by user"
    ) -> Task:
        task = await self.lock(task_id, principal_id)
        await self.redis.set(control_key(task.id), "pause", ex=24 * 3600)
        if task.state in (S.RUNNING, S.READY):
            task = await self.transition(task, S.PAUSED, reason=reason)
        elif task.state not in (S.CREATED, S.PLANNING, S.PAUSED):
            raise TaskError(409, f"cannot pause a task that is {task.state}")
        await self.commit()
        return task

    async def resume(self, task_id: uuid.UUID, principal_id: uuid.UUID) -> Task:
        task = await self.lock(task_id, principal_id)
        if task.state != S.PAUSED:
            raise TaskError(409, f"cannot resume a task that is {task.state}")
        if "budget reached" in (task.paused_reason or ""):
            task.budget = extended_budget(task.budget or {}, task.usage or {})
        await self.redis.delete(control_key(task.id))
        await self.event(task, "resume_requested")
        await self.commit()
        await self.enqueue(task.id)
        return task

    async def cancel(self, task_id: uuid.UUID, principal_id: uuid.UUID) -> Task:
        task = await self.lock(task_id, principal_id)
        if task.state in S.FINISHED:
            raise TaskError(409, f"task is already {task.state}")
        await self.redis.set(control_key(task.id), "cancel", ex=24 * 3600)
        task = await self.transition(task, S.CANCELLED, reason="cancelled by user")
        await self.commit()
        return task

    async def retry(self, task_id: uuid.UUID, principal_id: uuid.UUID) -> Task:
        task = await self.lock(task_id, principal_id)
        if task.state != S.FAILED:
            raise TaskError(409, f"cannot retry a task that is {task.state}")
        await self.redis.delete(control_key(task.id))
        task = await self.transition(task, S.RETRY, reason="retry requested")
        await self.commit()
        await self.enqueue(task.id)
        return task

    async def stop_all(self, principal_id: uuid.UUID, reason: str = "stop all") -> int:
        """Kill switch: pause everything in flight and tell every device to release control."""
        tasks = list(
            await self.db.scalars(
                select(Task).where(
                    Task.principal_id == principal_id, Task.state.in_(list(S.ACTIVE))
                )
            )
        )
        paused = 0
        for task in tasks:
            await self.redis.set(control_key(task.id), "pause", ex=24 * 3600)
            if task.state in (S.RUNNING, S.READY):
                await self.transition(task, S.PAUSED, reason=reason)
                paused += 1
        await write_audit(
            self.db,
            action="task.stop_all",
            actor_type="user",
            actor_id=str(principal_id),
            principal_id=principal_id,
            details={"paused": paused},
        )
        await self.commit()
        for device_id in await self.db.scalars(
            select(Device.id).where(Device.principal_id == principal_id, Device.status == "active")
        ):
            if await is_online(self.redis, device_id):
                await publish_device(self.redis, device_id, {"type": "stop"})
        return paused

    # --- approvals -------------------------------------------------------------------
    async def on_approval_decided(self, approval: Approval) -> None:
        """Called after an approval tied to a task is approved/executed, failed or rejected."""
        if approval.task_id is None:
            return
        task = await self.lock(approval.task_id)
        if task.state != S.AWAITING_APPROVAL:
            return
        step = await self.db.scalar(
            select(TaskStep).where(TaskStep.task_id == task.id, TaskStep.approval_id == approval.id)
        )
        if approval.status in ("rejected", "expired"):
            if step is not None:
                await self.finish_step(
                    task, step, step_state="failed", summary=f"{approval.status} by the CEO"
                )
            await self.transition(task, S.REJECTED, reason=f"approval {approval.status}")
            await self.commit()
            return
        if step is not None:
            await self.finish_step(
                task,
                step,
                step_state="done" if approval.status == "executed" else "failed",
                summary=approval.summary,
                output=approval.result,
                error=approval.error,
            )
        from app.taskengine.device_tools import preview

        await self.event(
            task,
            "approval_decided",
            {
                "approval_id": str(approval.id),
                "status": approval.status,
                "tool": approval.tool,
                "result": preview(approval.result) if approval.result else None,
                "error": approval.error,
            },
        )
        await self.transition(task, S.READY, reason=f"approval {approval.status}")
        await self.commit()
        await self.enqueue(task.id)
