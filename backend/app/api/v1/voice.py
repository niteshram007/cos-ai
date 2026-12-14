"""Voice input transcribed on this server (app.recordings.voice), for devices whose browser has
no speech recognition of its own (the desktop app, Firefox)."""

from __future__ import annotations

import base64
import json
import math
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import anyio
from fastapi import APIRouter, File, HTTPException, UploadFile, status

from app.api.deps import CurrentSession, RedisDep
from app.core.config import get_settings
from app.recordings.voice import result_key

router = APIRouter(tags=["voice"])

ACCEPTED = ("audio/", "video/webm", "video/mp4", "application/octet-stream")


# redis-py's connections time out reads after 5 s by default, so a long BLPOP would fail with a
# TimeoutError: wait in short blocking steps instead.
BLOCK_SECONDS = 3


async def _wait(redis: RedisDep, key: str, seconds: int) -> Any:
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        got = await redis.blpop([key], timeout=max(1, min(BLOCK_SECONDS, math.ceil(left))))
        if got is not None:
            return got
    return None


@router.get("/voice")
async def voice_info(session: CurrentSession) -> dict[str, Any]:
    s = get_settings()
    return {"server_transcription": s.voice_enabled, "max_seconds": 60}


@router.post("/voice/transcribe")
async def transcribe(
    session: CurrentSession, redis: RedisDep, audio: UploadFile = File(...)
) -> dict[str, Any]:
    """One short clip (up to 60 s) -> its text. Nothing is stored."""
    s = get_settings()
    if not s.voice_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voice_disabled")
    mime = (audio.content_type or "").lower()
    if not mime.startswith(ACCEPTED):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "not_audio")
    data = await audio.read(s.voice_max_bytes + 1)
    if len(data) > s.voice_max_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "clip_too_long")
    if len(data) < 100:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "empty_clip")
    hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
    rate = f"voice:rate:{session.principal_uuid}:{hour}"
    if int(await redis.incr(rate)) > s.voice_rate_per_hour:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_voice_clips")
    await redis.expire(rate, 3_600)

    from app.workers.celery_app import celery_app

    job = uuid.uuid4().hex
    payload = base64.b64encode(data).decode()
    await anyio.to_thread.run_sync(
        lambda: celery_app.send_task(
            "voice.transcribe", args=[job, payload], queue="voice", expires=s.voice_timeout_seconds
        )
    )
    got = await _wait(redis, result_key(job), s.voice_timeout_seconds)
    if got is None:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "voice_busy")
    result = json.loads(got[1])
    if result.get("error"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, result["error"])
    return {
        "text": result.get("text", ""),
        "seconds": result.get("seconds"),
        "truncated": bool(result.get("truncated")),
    }
