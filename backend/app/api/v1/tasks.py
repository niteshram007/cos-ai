"""Tasks API: create, list, inspect and control long-running agent tasks."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep
from app.db.models import Task, TaskEvent, TaskStep
from app.taskengine import state as S
from app.taskengine.enqueue import get_task_enqueue
from app.taskengine.service import Enqueue, TaskError, TaskService
from app.taskengine.views import event_view, step_view, task_view

router = APIRouter(prefix="/tasks", tags=["tasks"])
EnqueueDep = Annotated[Enqueue, Depends(get_task_enqueue)]


def _service(db: DbDep, redis: RedisDep, enqueue: EnqueueDep) -> TaskService:
    return TaskService(db, redis, enqueue)


ServiceDep = Annotated[TaskService, Depends(_service)]


def _raise(exc: TaskError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


class TaskIn(BaseModel):
    goal: str = Field(min_length=1, max_length=4_000)
    title: str | None = Field(default=None, max_length=200)
    device_id: uuid.UUID | None = None
    autonomy: Literal["auto", "ask_plan"] = "auto"


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_task(body: TaskIn, session: CurrentSession, svc: ServiceDep) -> dict[str, Any]:
    try:
        task = await svc.create(
            session.principal_uuid,
            goal=body.goal,
            title=body.title,
            device_id=body.device_id,
            autonomy=body.autonomy,
            origin="api",
        )
    except TaskError as exc:
        raise _raise(exc) from exc
    return task_view(task)


@router.get("")
async def list_tasks(
    session: CurrentSession,
    db: DbDep,
    state: Literal["active", "finished", "all"] = "active",
    limit: int = Query(default=50, le=200),
) -> dict[str, Any]:
    stmt = select(Task).where(Task.principal_id == session.principal_uuid)
    if state == "active":
        stmt = stmt.where(Task.state.in_(list(S.ACTIVE)))
    elif state == "finished":
        stmt = stmt.where(Task.state.in_(list(S.FINISHED)))
    rows = await db.scalars(stmt.order_by(Task.updated_at.desc()).limit(limit))
    return {"tasks": [task_view(t) for t in rows]}


@router.post("/stop-all")
async def stop_all(session: CurrentSession, svc: ServiceDep) -> dict[str, int]:
    return {"paused": await svc.stop_all(session.principal_uuid, reason="stop all (user)")}


@router.get("/{task_id}")
async def get_task(task_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    task = await db.scalar(
        select(Task).where(Task.id == task_id, Task.principal_id == session.principal_uuid)
    )
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found")
    steps = await db.scalars(
        select(TaskStep).where(TaskStep.task_id == task.id).order_by(TaskStep.index)
    )
    events = list(
        await db.scalars(
            select(TaskEvent)
            .where(TaskEvent.task_id == task.id)
            .order_by(TaskEvent.id.desc())
            .limit(100)
        )
    )
    return {
        **task_view(task),
        "steps": [step_view(s) for s in steps],
        "events": [event_view(e) for e in reversed(events)],
    }


@router.post("/{task_id}/{action}")
async def control(
    task_id: uuid.UUID,
    action: Literal["pause", "resume", "cancel", "retry"],
    session: CurrentSession,
    svc: ServiceDep,
) -> dict[str, Any]:
    try:
        handler = {
            "pause": svc.pause,
            "resume": svc.resume,
            "cancel": svc.cancel,
            "retry": svc.retry,
        }[action]
        task = await handler(task_id, session.principal_uuid)
    except TaskError as exc:
        raise _raise(exc) from exc
    return task_view(task)
