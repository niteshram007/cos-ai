"""Meeting recordings.

Device routes (`/devices/recordings`, bearer device token) are used by the desktop app while it
records: create, upload numbered chunks (retries are harmless), complete. The user routes
(`/recordings`, browser or desktop session) list, play, delete and upload recordings.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep
from app.audit.writer import write_audit
from app.core.config import get_settings
from app.db.models import Device, Principal, Recording
from app.devices.service import DeviceError, device_from_bearer
from app.recordings import autorecord, service
from app.recordings.service import RecordingError
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)

TASK_TRANSCRIBE = "recordings.transcribe"
TASK_CATCH_UP = "recordings.catch_up"
# Multipart uploads are spooled to the API container's /tmp (tmpfs, i.e. memory) first.
UPLOAD_MAX_BYTES = 200 * 1024 * 1024
UPLOAD_PART_BYTES = 4 * 1024 * 1024
UPLOAD_TYPES = ("audio/", "video/")

device_router = APIRouter(prefix="/devices/recordings", tags=["recordings"])
router = APIRouter(prefix="/recordings", tags=["recordings"])


def _http(exc: RecordingError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


def _enabled() -> None:
    # 409, never 403: the desktop client treats any 403 on a device route as "this device was
    # removed" and signs the computer out.
    if not get_settings().recordings_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "recordings are turned off on this server")


async def _queue(rec: Recording) -> None:
    """Hand the recording to the transcription worker. A failure here is not fatal: the
    `recordings.sweep` beat task re-queues uploaded recordings that never started."""
    import anyio

    try:
        await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(TASK_TRANSCRIBE, kwargs={"recording_id": str(rec.id)})
        )
    except Exception:  # noqa: BLE001 - broker down; the sweep retries
        log.warning("could not queue transcription", extra={"recording": str(rec.id)})


async def _device(request: Request, db: DbDep, redis: RedisDep) -> Device:
    try:
        return await device_from_bearer(db, redis, request.headers.get("authorization"))
    except DeviceError as exc:
        raise HTTPException(exc.status, exc.message) from exc


async def _device_recording(db: DbDep, device: Device, recording_id: uuid.UUID) -> Recording:
    rec = await db.get(Recording, recording_id)
    # Only the device that started a recording may add to it.
    if rec is None or rec.principal_id != device.principal_id or rec.device_id != device.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return rec


# --- device ----------------------------------------------------------------------------------


class StartIn(BaseModel):
    started_at: datetime
    title: str | None = Field(default=None, max_length=200)
    sample_rate: Literal[16000] = 16000
    channels: Literal[1, 2] = 2


class CompleteIn(BaseModel):
    chunk_count: int = Field(ge=1)
    ended_at: datetime | None = None


@device_router.get("/schedule")
async def schedule(request: Request, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    """Auto-record: the meetings in the next few hours and what to do when a call starts in
    one of them (record, ask first, or skip). See app/recordings/autorecord.py."""
    _enabled()
    device = await _device(request, db, redis)
    principal = await db.get(Principal, device.principal_id)
    if principal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return await autorecord.schedule(db, principal, datetime.now(timezone.utc))


@device_router.post("", status_code=status.HTTP_201_CREATED)
async def start(body: StartIn, request: Request, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    _enabled()
    device = await _device(request, db, redis)
    rec = Recording(
        principal_id=device.principal_id,
        device_id=device.id,
        origin="desktop",
        title=(body.title or "").strip() or None,
        status="recording",
        started_at=body.started_at.astimezone(timezone.utc),
        sample_rate=body.sample_rate,
        channels=body.channels,
        chunks=[],
        media_type="audio/wav",
    )
    db.add(rec)
    await db.flush()
    await write_audit(
        db,
        action="recording.started",
        actor_type="user",
        actor_id=str(device.principal_id),
        principal_id=device.principal_id,
        target=str(rec.id),
        details={"device_id": str(device.id)},
    )
    await db.commit()
    return {**service.view(rec), "chunk_max_bytes": get_settings().recording_chunk_max_bytes}


@device_router.put("/{recording_id}/chunks/{seq}")
async def put_chunk(
    recording_id: uuid.UUID, seq: int, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    limit = get_settings().recording_chunk_max_bytes
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > limit:
            raise HTTPException(413, "chunk is too large")
    try:
        stored = await service.add_chunk(db, rec, seq, bytes(data))
    except RecordingError as exc:
        raise _http(exc) from exc
    return {"seq": seq, "stored": stored, "chunks": len(rec.chunks)}


@device_router.post("/{recording_id}/complete")
async def complete(
    recording_id: uuid.UUID, body: CompleteIn, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    try:
        ready = await service.complete(
            db, rec, chunk_count=body.chunk_count, ended_at=body.ended_at
        )
    except RecordingError as exc:
        raise _http(exc) from exc
    if ready:
        await _queue(rec)
    return service.view(rec)


async def _forget_catch_up(redis: Any, recording_id: uuid.UUID) -> None:
    """A discarded recording leaves no catch-up transcript behind in Redis."""
    job = await redis.get(f"catchup-active:{recording_id}")
    keys = [f"catchup-active:{recording_id}"] + ([f"catchup:{job}"] if job else [])
    await redis.delete(*keys)


class CatchUpIn(BaseModel):
    minutes: int = Field(default=5, ge=1, le=15)


@device_router.post("/{recording_id}/catch-up", status_code=status.HTTP_202_ACCEPTED)
async def catch_up(
    recording_id: uuid.UUID, body: CatchUpIn, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    """ "What did I miss?" during a recording: transcribe and summarise the last few minutes
    uploaded so far. Runs on the transcription queue; poll GET /catch-up/{job_id}."""
    import json

    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    if rec.status != "recording" or not rec.chunks:
        raise HTTPException(status.HTTP_409_CONFLICT, "nothing recorded yet")
    job_id = str(uuid.uuid4())
    # One at a time per recording: each request is minutes of speech-to-text on the single
    # transcription worker. The worker clears this key when it finishes.
    if not await redis.set(f"catchup-active:{rec.id}", job_id, nx=True, ex=15 * 60):
        raise HTTPException(status.HTTP_409_CONFLICT, "already catching you up; one moment")
    await redis.set(
        f"catchup:{job_id}",
        json.dumps(
            {
                "status": "queued",
                "principal_id": str(device.principal_id),
                "recording_id": str(rec.id),
            }
        ),
        ex=60 * 60,
    )
    import anyio

    try:
        await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(
                TASK_CATCH_UP,
                kwargs={"recording_id": str(rec.id), "job_id": job_id, "minutes": body.minutes},
            )
        )
    except Exception as exc:  # noqa: BLE001
        await redis.delete(f"catchup-active:{rec.id}", f"catchup:{job_id}")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "the server is busy; try again"
        ) from exc
    return {"job_id": job_id}


@device_router.get("/catch-up/{job_id}")
async def catch_up_result(
    job_id: uuid.UUID, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    import json

    device = await _device(request, db, redis)
    raw = await redis.get(f"catchup:{job_id}")
    data = json.loads(raw) if raw else None
    if not data or data.get("principal_id") != str(device.principal_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    data.pop("principal_id", None)
    data.pop("recording_id", None)
    return data


@device_router.delete("/{recording_id}")
async def device_delete(
    recording_id: uuid.UUID, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    """Discard a recording from the desktop (the user cancelled it)."""
    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    await _forget_catch_up(redis, rec.id)
    if rec.status != "deleted":
        await service.delete_recording(
            db, rec, actor_type="user", actor_id=str(device.principal_id), via=f"device:{device.id}"
        )
    return {"deleted": True}


# --- user ------------------------------------------------------------------------------------


async def _own(db: DbDep, session: CurrentSession, recording_id: uuid.UUID) -> Recording:
    rec = await db.get(Recording, recording_id)
    if rec is None or rec.principal_id != session.principal_uuid or rec.status == "deleted":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return rec


@router.get("")
async def list_recordings(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    rows = await db.scalars(
        select(Recording)
        .where(Recording.principal_id == session.principal_uuid, Recording.status != "deleted")
        .order_by(Recording.started_at.desc())
        .limit(100)
    )
    return {"recordings": [service.view(r) for r in rows]}


@router.get("/{recording_id}")
async def get_recording(
    recording_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    return service.view(await _own(db, session, recording_id))


@router.get("/{recording_id}/audio")
async def audio(
    recording_id: uuid.UUID, request: Request, session: CurrentSession, db: DbDep
) -> Response:
    """Stream the audio (WAV for desktop recordings, the original file for uploads). Supports a
    single HTTP Range so the player can seek; one chunk is decrypted at a time."""
    import anyio

    rec = await _own(db, session, recording_id)
    if rec.audio_deleted_at is not None or not rec.chunks or rec.status == "recording":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "the audio is no longer kept")
    try:
        size = await anyio.to_thread.run_sync(service.audio_size, rec)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "the audio is no longer kept") from exc
    start, end, partial = 0, size - 1, False
    wanted = request.headers.get("range", "")
    if wanted.startswith("bytes=") and "," not in wanted:
        first, _, last = wanted[6:].partition("-")
        try:
            if first:
                start, end = int(first), int(last) if last else size - 1
            elif last:  # suffix range: the last N bytes
                start, end = max(0, size - int(last)), size - 1
            end = min(end, size - 1)
        except ValueError:
            start, end = 0, size - 1
        else:
            if start > end or start >= size:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            partial = True
    if start == 0:
        await write_audit(
            db,
            action="recording.audio_viewed",
            actor_type="user",
            actor_id=session.principal_id,
            principal_id=session.principal_uuid,
            target=str(rec.id),
        )
        await db.commit()
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    media = (
        "audio/wav" if rec.origin == "desktop" else (rec.media_type or "application/octet-stream")
    )
    return StreamingResponse(
        service.iter_audio(rec, start, end),
        status_code=206 if partial else 200,
        media_type=media,
        headers=headers,
    )


@router.delete("/{recording_id}")
async def delete(
    recording_id: uuid.UUID, session: CurrentSession, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    rec = await _own(db, session, recording_id)
    await _forget_catch_up(redis, rec.id)
    await service.delete_recording(db, rec, actor_type="user", actor_id=session.principal_id)
    return {"deleted": True}


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload(
    session: CurrentSession,
    db: DbDep,
    file: UploadFile = File(...),
    title: str | None = Form(default=None, max_length=200),
    started_at: datetime | None = Form(default=None),
) -> dict[str, Any]:
    """Upload an audio or video file of a conversation; it is transcribed like a recording."""
    _enabled()
    media = (file.content_type or "").lower()
    if not media.startswith(UPLOAD_TYPES):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "upload an audio or video file")
    start = (started_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rec = Recording(
        id=uuid.uuid4(),
        principal_id=session.principal_uuid,
        origin="upload",
        title=(title or file.filename or "").strip()[:200] or None,
        status="recording",
        started_at=start,
        channels=1,
        chunks=[],
        media_type=media[:127],
    )
    db.add(rec)
    await db.flush()
    total, seq = 0, 0
    try:
        while part := await file.read(UPLOAD_PART_BYTES):
            total += len(part)
            if total > UPLOAD_MAX_BYTES:
                raise RecordingError(413, f"files up to {UPLOAD_MAX_BYTES // (1024 * 1024)} MB")
            await service.add_chunk(db, rec, seq, part)
            seq += 1
        if seq == 0:
            raise RecordingError(422, "the file is empty")
        await service.complete(db, rec, chunk_count=seq, ended_at=None)
    except BaseException as exc:
        await db.rollback()
        await service.remove_audio(rec)
        stale = await db.get(Recording, rec.id)
        if stale is not None:
            await db.delete(stale)
            await db.commit()
        if isinstance(exc, RecordingError):
            raise _http(exc) from exc
        raise
    await write_audit(
        db,
        action="recording.uploaded",
        actor_type="user",
        actor_id=session.principal_id,
        principal_id=session.principal_uuid,
        target=str(rec.id),
        details={"bytes": total},
    )
    await db.commit()
    await _queue(rec)
    return service.view(rec)
