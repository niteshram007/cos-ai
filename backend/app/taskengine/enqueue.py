from __future__ import annotations

import uuid

import anyio

from app.taskengine.service import Enqueue

TASK_RUN = "tasks.run"


async def celery_enqueue(task_id: uuid.UUID, countdown: int = 0) -> None:
    from app.workers.celery_app import celery_app

    await anyio.to_thread.run_sync(
        lambda: celery_app.send_task(
            TASK_RUN, kwargs={"task_id": str(task_id)}, countdown=countdown
        )
    )


def get_task_enqueue() -> Enqueue:
    """FastAPI dependency (overridden in tests)."""
    return celery_enqueue
