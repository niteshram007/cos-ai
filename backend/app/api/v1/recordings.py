"""Meeting recordings.

Device routes (`/devices/recordings`, bearer device token) are used by the desktop app while it
records: create, upload numbered chunks (retries are harmless), complete. The user routes
(`/recordings`, browser or desktop session) list, play, delete and upload recordings.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep
from app.audit.writer import write_audit
from app.core.config import get_settings
from app.db.models import Device, Principal, Recording
from app.devices.service import DeviceError, device_from_bearer
from app.recordings import autorecord, presence, service
from app.recordings.service import RecordingError
from app.workers.celery_app import celery_app

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

log = logging.getLogger(__name__)

TASK_TRANSCRIBE = "recordings.transcribe"
TASK_TRANSCRIBE_LIVE = "recordings.transcribe_live"
TASK_CATCH_UP = "recordings.catch_up"
# Uploaded files (videos of long meetings) up to 2 GB. The multipart body is parsed as it
# streams in and stored as sealed 4 MB chunks: it is never spooled to the API container's /tmp
# (a tmpfs, i.e. memory under the API's 2 GB cap) nor held in memory.
UPLOAD_MAX_BYTES = 2 * 1024 * 1024 * 1024
UPLOAD_PART_BYTES = 4 * 1024 * 1024
UPLOAD_TYPES = ("audio/", "video/")
UPLOAD_FIELD_MAX_BYTES = 4096  # title / started_at
UPLOAD_FORM_OVERHEAD = 64 * 1024  # boundaries, part headers and the small fields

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


async def _queue_live(rec: Recording) -> None:
    """Transcribe the windows uploaded so far while the recording continues. Best effort: a job
    that is never queued only leaves more for the next one or the final transcription."""
    import anyio

    try:
        await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(
                TASK_TRANSCRIBE_LIVE, kwargs={"recording_id": str(rec.id)}, expires=60 * 60
            )
        )
    except Exception:  # noqa: BLE001
        log.warning("could not queue live transcription", extra={"recording": str(rec.id)})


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


async def _put_chunk(request: Request, db: DbDep, rec: Recording, seq: int) -> dict[str, Any]:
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
    if stored and service.live_due(rec, len(data)):
        await _queue_live(rec)
    return {"seq": seq, "stored": stored, "chunks": len(rec.chunks)}


async def _complete(db: DbDep, rec: Recording, body: CompleteIn) -> dict[str, Any]:
    try:
        ready = await service.complete(
            db, rec, chunk_count=body.chunk_count, ended_at=body.ended_at
        )
    except RecordingError as exc:
        raise _http(exc) from exc
    if ready:
        await _queue(rec)
    return service.view(rec)


@device_router.put("/{recording_id}/chunks/{seq}")
async def put_chunk(
    recording_id: uuid.UUID, seq: int, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    return await _put_chunk(request, db, rec, seq)


@device_router.post("/{recording_id}/complete")
async def complete(
    recording_id: uuid.UUID, body: CompleteIn, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    return await _complete(db, rec, body)


async def _forget_catch_up(redis: Any, recording_id: uuid.UUID) -> None:
    """A discarded recording leaves no catch-up transcript behind in Redis."""
    job = await redis.get(f"catchup-active:{recording_id}")
    keys = [f"catchup-active:{recording_id}"] + ([f"catchup:{job}"] if job else [])
    await redis.delete(*keys)


class CatchUpIn(BaseModel):
    minutes: int = Field(default=5, ge=1, le=15)


async def _start_catch_up(
    redis: Any, rec: Recording, principal_id: uuid.UUID, minutes: int
) -> dict[str, Any]:
    import json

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
            {"status": "queued", "principal_id": str(principal_id), "recording_id": str(rec.id)}
        ),
        ex=60 * 60,
    )
    import anyio

    try:
        await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(
                TASK_CATCH_UP,
                kwargs={"recording_id": str(rec.id), "job_id": job_id, "minutes": minutes},
            )
        )
    except Exception as exc:  # noqa: BLE001
        await redis.delete(f"catchup-active:{rec.id}", f"catchup:{job_id}")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "the server is busy; try again"
        ) from exc
    return {"job_id": job_id}


async def _catch_up_result(
    redis: Any, job_id: uuid.UUID, principal_id: uuid.UUID
) -> dict[str, Any]:
    import json

    raw = await redis.get(f"catchup:{job_id}")
    data = json.loads(raw) if raw else None
    if not data or data.get("principal_id") != str(principal_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    data.pop("principal_id", None)
    data.pop("recording_id", None)
    return dict(data)


@device_router.post("/{recording_id}/catch-up", status_code=status.HTTP_202_ACCEPTED)
async def catch_up(
    recording_id: uuid.UUID, body: CatchUpIn, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    """ "What did I miss?" during a recording: transcribe and summarise the last few minutes
    uploaded so far. Runs on the transcription queue; poll GET /catch-up/{job_id}."""
    device = await _device(request, db, redis)
    rec = await _device_recording(db, device, recording_id)
    return await _start_catch_up(redis, rec, device.principal_id, body.minutes)


@device_router.get("/catch-up/{job_id}")
async def catch_up_result(
    job_id: uuid.UUID, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    device = await _device(request, db, redis)
    return await _catch_up_result(redis, job_id, device.principal_id)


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


# --- browser recorder (same PCM format and live transcription as the desktop app) ---------------


class LiveStartIn(BaseModel):
    started_at: datetime
    title: str | None = Field(default=None, max_length=200)
    channels: Literal[1, 2] = 2


async def _live(db: DbDep, session: CurrentSession, recording_id: uuid.UUID) -> Recording:
    rec = await _own(db, session, recording_id)
    if rec.origin != "browser":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return rec


@router.get("/live/schedule")
async def live_schedule(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    """Meetings in the next few hours and what to do when one starts (the browser prompts)."""
    _enabled()
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return await autorecord.schedule(db, principal, datetime.now(timezone.utc))


@router.get("/live/call-status")
async def live_call_status(session: CurrentSession, db: DbDep, redis: RedisDep) -> dict[str, Any]:
    """Whether Teams shows the person in a call now; the browser starts recording when it does.

    "mode" is their "when a meeting starts" setting (auto | ask | off, within the organisation's
    rules). {"mode", "available": true, "in_call": bool, "activity": str}, or
    {"mode", "available": false, "reason": ...}; with mode "off" Teams isn't asked.
    """
    _enabled()
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    mode = autorecord.mode_for(principal)
    if mode == "off":
        return {"mode": mode, "available": False, "reason": "off"}
    return {"mode": mode, **await presence.call_status(redis, principal, db=db)}


@router.post("/live", status_code=status.HTTP_201_CREATED)
async def live_start(body: LiveStartIn, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    """Start recording a meeting in the browser: 16 kHz 16-bit PCM chunks (channel 0 the
    microphone, channel 1 the shared meeting tab), transcribed while it runs."""
    _enabled()
    rec = Recording(
        principal_id=session.principal_uuid,
        device_id=None,
        origin="browser",
        title=(body.title or "").strip() or None,
        status="recording",
        started_at=body.started_at.astimezone(timezone.utc),
        sample_rate=16000,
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
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=str(rec.id),
        details={"origin": "browser"},
    )
    await db.commit()
    return {**service.view(rec), "chunk_max_bytes": get_settings().recording_chunk_max_bytes}


@router.put("/live/{recording_id}/chunks/{seq}")
async def live_chunk(
    recording_id: uuid.UUID, seq: int, request: Request, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    rec = await _live(db, session, recording_id)
    return await _put_chunk(request, db, rec, seq)


@router.post("/live/{recording_id}/complete")
async def live_complete(
    recording_id: uuid.UUID, body: CompleteIn, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    rec = await _live(db, session, recording_id)
    return await _complete(db, rec, body)


@router.post("/live/{recording_id}/catch-up", status_code=status.HTTP_202_ACCEPTED)
async def live_catch_up(
    recording_id: uuid.UUID, body: CatchUpIn, session: CurrentSession, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    rec = await _live(db, session, recording_id)
    return await _start_catch_up(redis, rec, session.principal_uuid, body.minutes)


@router.get("/live/catch-up/{job_id}")
async def live_catch_up_result(
    job_id: uuid.UUID, session: CurrentSession, redis: RedisDep
) -> dict[str, Any]:
    return await _catch_up_result(redis, job_id, session.principal_uuid)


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
        "audio/wav"
        if rec.origin in service.PCM_ORIGINS
        else (rec.media_type or "application/octet-stream")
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


class _FormEvents:
    """python-multipart callbacks, collected as events and handled (with awaits) after each
    piece of the body is fed to the parser."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self._headers: dict[bytes, bytes] = {}
        self._name = b""
        self._value = b""

    def callbacks(self) -> MultipartCallbacks:
        return {
            "on_part_begin": self._begin,
            "on_header_field": self._header_field,
            "on_header_value": self._header_value,
            "on_header_end": self._header_end,
            "on_headers_finished": self._headers_finished,
            "on_part_data": self._data,
            "on_part_end": self._end,
        }

    def _begin(self) -> None:
        self._headers = {}

    def _header_field(self, data: bytes, start: int, end: int) -> None:
        self._name += data[start:end]
        self._check()

    def _header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]
        self._check()

    def _check(self) -> None:
        if len(self._name) + len(self._value) > UPLOAD_FIELD_MAX_BYTES:
            raise RecordingError(422, "the upload is not a valid form")

    def _header_end(self) -> None:
        self._headers[self._name.lower()] = self._value
        self._name, self._value = b"", b""

    def _headers_finished(self) -> None:
        self.events.append(("part", dict(self._headers)))

    def _data(self, data: bytes, start: int, end: int) -> None:
        self.events.append(("data", bytes(data[start:end])))

    def _end(self) -> None:
        self.events.append(("end", None))

    def drain(self) -> list[tuple[str, Any]]:
        out, self.events = self.events, []
        return out


_UPLOAD_DOC = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "title": {"type": "string", "maxLength": 200},
                        "started_at": {"type": "string", "format": "date-time"},
                    },
                }
            }
        },
    }
}


@router.post("/upload", status_code=status.HTTP_201_CREATED, openapi_extra=_UPLOAD_DOC)
async def upload(request: Request, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    """Upload an audio or video file of a conversation (multipart: `file`, optional `title` and
    `started_at`); it is transcribed like a recording. The body is parsed as it arrives and
    stored chunk by chunk, so a 2 GB video needs neither memory nor temporary space."""
    from pydantic import TypeAdapter, ValidationError
    from python_multipart.exceptions import FormParserError
    from python_multipart.multipart import MultipartParser, parse_options_header

    _enabled()
    ctype, params = parse_options_header(request.headers.get("content-type", ""))
    if ctype != b"multipart/form-data" or not params.get(b"boundary"):
        raise HTTPException(422, "send the file as a form upload")
    mb = UPLOAD_MAX_BYTES / (1024 * 1024)
    limit_text = f"files up to {mb / 1024:g} GB" if mb >= 1024 else f"files up to {mb:g} MB"
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > UPLOAD_MAX_BYTES + UPLOAD_FORM_OVERHEAD:
        raise HTTPException(413, limit_text)

    events = _FormEvents()
    parser = MultipartParser(params[b"boundary"], events.callbacks())
    rec: Recording | None = None
    filename = ""
    fields: dict[str, bytearray] = {}
    part: str | None = None  # "file", a field name, or None (a part that is ignored)
    buf = bytearray()
    total, seq = 0, 0

    async def flush(final: bool) -> None:
        nonlocal seq
        assert rec is not None
        while len(buf) >= UPLOAD_PART_BYTES or (final and buf):
            piece = bytes(buf[:UPLOAD_PART_BYTES])
            del buf[:UPLOAD_PART_BYTES]
            await service.add_chunk(db, rec, seq, piece)
            seq += 1

    async def handle(kind: str, value: Any) -> None:
        nonlocal rec, filename, part, total
        if kind == "part":
            _disp, opts = parse_options_header(value.get(b"content-disposition", b""))
            name = opts.get(b"name", b"").decode("utf-8", "replace")
            if b"filename" in opts:
                if name != "file" or rec is not None:
                    part = None
                    return
                media = value.get(b"content-type", b"").decode("latin-1").strip().lower()
                if not media.startswith(UPLOAD_TYPES):
                    raise RecordingError(415, "upload an audio or video file")
                filename = opts[b"filename"].decode("utf-8", "replace")
                rec = Recording(
                    id=uuid.uuid4(),
                    principal_id=session.principal_uuid,
                    origin="upload",
                    title=None,
                    status="recording",
                    started_at=datetime.now(timezone.utc),
                    channels=1,
                    chunks=[],
                    media_type=media[:127],
                )
                db.add(rec)
                await db.flush()
                part = "file"
            elif name in ("title", "started_at"):
                part = name
                fields[name] = bytearray()
            else:
                part = None
        elif kind == "data":
            if part == "file":
                total += len(value)
                if total > UPLOAD_MAX_BYTES:
                    raise RecordingError(413, limit_text)
                buf.extend(value)
                await flush(final=False)
            elif part is not None:
                fields[part].extend(value)
                if len(fields[part]) > UPLOAD_FIELD_MAX_BYTES:
                    raise RecordingError(422, f"{part} is too long")
        elif kind == "end":
            if part == "file":
                await flush(final=True)
            part = None

    try:
        try:
            async for piece in request.stream():
                parser.write(piece)
                for kind, value in events.drain():
                    await handle(kind, value)
            parser.finalize()
            for kind, value in events.drain():
                await handle(kind, value)
        except FormParserError as exc:
            raise RecordingError(422, "the upload is not a valid form") from exc
        if rec is None:
            raise RecordingError(422, "attach an audio or video file")
        if seq == 0:
            raise RecordingError(422, "the file is empty")
        title = fields.get("title", bytearray()).decode("utf-8", "replace").strip()
        if len(title) > 200:
            raise RecordingError(422, "the title is too long (200 characters at most)")
        rec.title = (title or filename.strip())[:200] or None
        if raw := fields.get("started_at", bytearray()).decode("utf-8", "replace").strip():
            try:
                given = TypeAdapter(datetime).validate_python(raw)
            except ValidationError as exc:
                raise RecordingError(422, "started_at is not a date and time") from exc
            if given.tzinfo is None:
                given = given.replace(tzinfo=timezone.utc)
            rec.started_at = given.astimezone(timezone.utc)
        elif named := service.upload_time_from_name(filename):
            # A Teams or Zoom recording: its file name says when the call started.
            rec.started_at = named
        await db.flush()
        await service.complete(db, rec, chunk_count=seq, ended_at=None)
    except BaseException as exc:
        # Read before the rollback expires the row (chunks may already be committed).
        made = (rec.id, rec.principal_id) if rec is not None else None
        await db.rollback()
        if made is not None:
            rec_id, owner = made
            await service.remove_audio(Recording(id=rec_id, principal_id=owner))
            stale = await db.get(Recording, rec_id)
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
