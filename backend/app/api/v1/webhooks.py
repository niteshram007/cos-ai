"""Public endpoints Microsoft Graph calls. Not session-authenticated: authenticity comes from the
per-subscription clientState secret (and tenant id). Must answer within seconds."""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, Response

from app.api.deps import RedisDep, SettingsDep
from app.connectors.microsoft.webhooks import (
    ClientStateVerifier,
    Enqueue,
    IntakeResult,
    NotificationIntake,
)
from app.core.metrics import record_webhook
from app.db.session import get_sessionmaker

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks/graph", tags=["webhooks"])

MAX_BODY_BYTES = 1_000_000


async def celery_enqueue(task_name: str, kwargs: dict[str, Any], countdown: int) -> None:
    from app.workers.celery_app import celery_app

    await anyio.to_thread.run_sync(
        lambda: celery_app.send_task(task_name, kwargs=kwargs, countdown=countdown)
    )


def get_enqueue() -> Enqueue:
    return celery_enqueue


def get_intake(
    redis: RedisDep, settings: SettingsDep, enqueue: Annotated[Enqueue, Depends(get_enqueue)]
) -> NotificationIntake:
    return NotificationIntake(
        redis=redis,
        verifier=ClientStateVerifier(redis, get_sessionmaker()),
        enqueue=enqueue,
        tenant_id=settings.entra_tenant_id,
        dedupe_seconds=settings.webhook_dedupe_seconds,
    )


IntakeDep = Annotated[NotificationIntake, Depends(get_intake)]


async def _read_json(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "payload too large")
    try:
        body = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid json") from exc
    if not isinstance(body, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid payload")
    return body


def _record(result: IntakeResult) -> None:
    for name in ("accepted", "duplicates", "rejected"):
        if getattr(result, name):
            record_webhook(name, getattr(result, name))


def _validation_echo(token: str) -> PlainTextResponse:
    # Graph's subscription handshake: echo the token as text/plain within 10 seconds.
    return PlainTextResponse(token, status_code=status.HTTP_200_OK)


@router.post("")
async def graph_notifications(
    request: Request,
    intake: IntakeDep,
    validationToken: str | None = None,  # noqa: N803
) -> Response:
    if validationToken is not None:
        record_webhook("validation")
        return _validation_echo(validationToken)
    result = await intake.handle_changes(await _read_json(request))
    _record(result)
    log.info("graph notifications", extra=vars(result))
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/lifecycle")
async def graph_lifecycle(
    request: Request,
    intake: IntakeDep,
    validationToken: str | None = None,  # noqa: N803
) -> Response:
    if validationToken is not None:
        record_webhook("validation")
        return _validation_echo(validationToken)
    result = await intake.handle_lifecycle(await _read_json(request))
    _record(result)
    log.info("graph lifecycle notifications", extra=vars(result))
    return Response(status_code=status.HTTP_202_ACCEPTED)
