"""Meeting recorder: captures the microphone and the computer's sound, and streams them to the
COS AI server, which transcribes them there (no meeting bot joins the call).

Audio: 16 kHz, 16-bit, 2 channels, interleaved: channel 0 = microphone (the user), channel 1 =
system audio (everyone else on the call). The server uses the two channels to tell the user's
voice from the others'.

Reliability: every 30-second chunk is first written to an encrypted spool on disk
(<data dir>/recordings/<id>/<seq>.chunk, AES-GCM with the device data key), then uploaded in
order with retries. A network drop loses nothing; a recording whose upload didn't finish is
resumed the next time the runtime starts (`resume_pending`).

Audio sources are pluggable (`AudioSource`): `SoundcardSource` covers Windows (WASAPI loopback)
and Linux (PulseAudio/PipeWire monitor); `macaudio.MacHelperSource` covers macOS 13+ through the
bundled ScreenCaptureKit helper `cos-audio-mac`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cos_runtime.securefs import private_dir, write_private

if TYPE_CHECKING:
    from cos_runtime.runtime import Runtime

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
CHANNELS = 2
FRAME_BYTES = 2 * CHANNELS
CHUNK_SECONDS = 30
CHUNK_FRAMES = SAMPLE_RATE * CHUNK_SECONDS
READ_FRAMES = SAMPLE_RATE // 10  # 100 ms per read from the source
MAX_SECONDS = 4 * 60 * 60  # the server's limit
RETRY_DELAYS = (1, 2, 5, 10, 30, 60)


class RecorderError(Exception):
    pass


class AudioSource(Protocol):
    def start(self) -> None: ...

    def read(self, frames: int) -> bytes:
        """Block until `frames` frames are available; interleaved s16le, 2 channels."""
        ...

    def stop(self) -> None: ...


class SoundcardSource:
    """Default microphone + loopback of the default speakers (Windows WASAPI, Linux Pulse)."""

    def __init__(self) -> None:
        try:
            import soundcard as sc  # noqa: F401
        except Exception as exc:  # missing library or no audio subsystem
            raise RecorderError(f"audio capture is not available here: {exc}") from exc
        self._mic: Any = None
        self._loop: Any = None

    def start(self) -> None:
        import soundcard as sc

        try:
            speaker = sc.default_speaker()
            loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            mic = sc.default_microphone()
            self._mic = mic.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=READ_FRAMES)
            self._loop = loopback.recorder(
                samplerate=SAMPLE_RATE, channels=1, blocksize=READ_FRAMES
            )
            self._mic.__enter__()
            self._loop.__enter__()
        except Exception as exc:
            self.stop()
            raise RecorderError(f"could not open the microphone or system audio: {exc}") from exc

    def read(self, frames: int) -> bytes:
        import numpy as np

        mic = self._mic.record(numframes=frames)[:, 0]
        system = self._loop.record(numframes=frames)[:, 0]
        n = min(mic.size, system.size)
        both = np.stack([mic[:n], system[:n]], axis=1)
        return (np.clip(both, -1.0, 1.0) * 32767).astype("<i2").tobytes()

    def stop(self) -> None:
        for rec in (self._mic, self._loop):
            if rec is not None:
                try:
                    rec.__exit__(None, None, None)
                except Exception:  # noqa: S110 - best effort
                    pass
        self._mic = self._loop = None


def default_source() -> AudioSource:
    if sys.platform == "darwin":
        from cos_runtime.macaudio import MacHelperSource, helper_path

        helper = helper_path()
        if helper is None:
            raise RecorderError("this version of the app can't record on macOS; update it")
        return MacHelperSource(helper)
    return SoundcardSource()


class Recorder:
    """Threads: the capture thread only reads audio and writes chunk files. Everything else,
    including meta.json, happens on the event loop, so its read-modify-write never races."""

    def __init__(self, runtime: Runtime, source_factory: Any = default_source) -> None:
        self.runtime = runtime
        self._source_factory = source_factory
        self._root = runtime.data_dir / "recordings"
        self._failed = runtime.data_dir / "recordings-failed"
        self._lock = asyncio.Lock()
        self._active: dict[str, Any] | None = None
        self._source: AudioSource | None = None
        self._thread: threading.Thread | None = None
        self._stop: threading.Event = threading.Event()
        self._uploader: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self.last_error: str | None = None

    # --- spool -----------------------------------------------------------------------
    def _aead(self) -> AESGCM:
        return AESGCM(self.runtime.credentials.data_key())

    def _dir(self, rid: str) -> Path:
        return self._root / rid

    def _write_chunk(self, rid: str, seq: int, pcm: bytes) -> None:
        nonce = os.urandom(12)
        sealed = nonce + self._aead().encrypt(nonce, pcm, f"{rid}:{seq}".encode())
        write_private(self._dir(rid) / f"{seq:06d}.chunk", sealed)

    def _read_chunk(self, rid: str, seq: int) -> bytes:
        raw = (self._dir(rid) / f"{seq:06d}.chunk").read_bytes()
        return self._aead().decrypt(raw[:12], raw[12:], f"{rid}:{seq}".encode())

    def _pending(self, rid: str) -> list[int]:
        return sorted(int(p.stem) for p in self._dir(rid).glob("*.chunk"))

    def _save_meta(self, rid: str, meta: dict[str, Any]) -> None:
        write_private(self._dir(rid) / "meta.json", json.dumps(meta).encode())

    def _load_meta(self, rid: str) -> dict[str, Any] | None:
        try:
            return json.loads((self._dir(rid) / "meta.json").read_text())
        except (OSError, ValueError):
            return None

    def _update_meta(self, rid: str, **changes: Any) -> dict[str, Any]:
        """Load, change and save meta.json with no await in between (event loop only)."""
        meta = self._load_meta(rid) or {"id": rid}
        meta.update(changes)
        if self._dir(rid).is_dir():
            self._save_meta(rid, meta)
        return meta

    def _spools(self) -> list[Path]:
        if not self._root.is_dir():
            return []
        return [d for d in self._root.iterdir() if d.is_dir() and (d / "meta.json").exists()]

    def _set_aside(self, rid: str, reason: str) -> None:
        """The server refused this recording for good: keep the spool out of the upload queue
        (in recordings-failed/) so later recordings still upload."""
        private_dir(self._failed)
        target = self._failed / rid
        shutil.rmtree(target, ignore_errors=True)
        try:
            shutil.move(str(self._dir(rid)), str(target))
        except OSError:
            shutil.rmtree(self._dir(rid), ignore_errors=True)
        self.last_error = f"a recording could not be uploaded: {reason}"
        log.warning("recording set aside", extra={"recording": rid, "reason": reason})

    # --- status ----------------------------------------------------------------------
    def _capturing(self) -> bool:
        return self._active is not None and self._thread is not None and self._thread.is_alive()

    def status(self) -> dict[str, Any]:
        a = self._active
        pending = sum(len(self._pending(d.name)) for d in self._spools())
        if a is None or not self._capturing():
            return {"recording": False, "pending_chunks": pending, "error": self.last_error}
        return {
            "recording": True,
            "recording_id": a["id"],
            "title": a.get("title"),
            "started_at": a["started_at"],
            "elapsed_seconds": int(time.monotonic() - a["t0"]),
            "pending_chunks": pending,
            "error": self.last_error,
        }

    # --- start / stop ----------------------------------------------------------------
    async def start(self, title: str | None = None) -> dict[str, Any]:
        async with self._lock:
            if self._active is not None and not self._capturing():
                # Capture ended on its own (device unplugged, 4-hour limit): close it first.
                await self._stop_locked()
            if self._active is not None:
                raise RecorderError("already recording")
            if not self.runtime.paired:
                raise RecorderError("this computer is not signed in")
            source = self._source_factory()
            started = datetime.now(timezone.utc)
            r, _ = await self.runtime.client._device_request(
                "POST",
                "/api/v1/devices/recordings",
                json={"started_at": started.isoformat(), "title": title, "channels": CHANNELS},
            )
            if r.status_code != 201:
                try:
                    detail = r.json().get("detail")
                except ValueError:
                    detail = None
                raise RecorderError(
                    f"the server refused the recording ({r.status_code})"
                    + (f": {detail}" if detail else "")
                )
            rid = str(r.json()["id"])
            private_dir(self._dir(rid))
            meta = {"id": rid, "title": title, "started_at": started.isoformat(), "done": False}
            self._save_meta(rid, meta)
            try:
                source.start()
            except Exception:
                await self._discard_on_server(rid)
                shutil.rmtree(self._dir(rid), ignore_errors=True)
                raise
            self._source = source
            self._active = {**meta, "t0": time.monotonic()}
            self._stop = threading.Event()  # fresh per recording: a stuck old thread stays stopped
            self.last_error = None
            self._event_loop = asyncio.get_running_loop()
            self._thread = threading.Thread(
                target=self._capture,
                args=(rid, source, self._stop, self._event_loop),
                name="cos-recorder",
                daemon=True,
            )
            self._thread.start()
            self._ensure_uploader()
            log.info("recording started", extra={"recording": rid})
            return self.status()

    def _capture(
        self, rid: str, source: AudioSource, stop: threading.Event, loop: asyncio.AbstractEventLoop
    ) -> None:
        """Capture thread: fills 30 s chunks and writes them to the spool. It never touches
        meta.json; the final chunk count is handed to the event loop."""
        buf = bytearray()
        seq = 0
        started = time.monotonic()
        error: str | None = None
        try:
            while not stop.is_set():
                buf += source.read(READ_FRAMES)
                if len(buf) >= CHUNK_FRAMES * FRAME_BYTES:
                    self._write_chunk(rid, seq, bytes(buf[: CHUNK_FRAMES * FRAME_BYTES]))
                    del buf[: CHUNK_FRAMES * FRAME_BYTES]
                    seq += 1
                    loop.call_soon_threadsafe(self._wake.set)
                if time.monotonic() - started >= MAX_SECONDS:
                    error = "stopped at the 4-hour limit"
                    break
        except Exception as exc:
            error = f"audio capture failed: {exc}"
            log.warning("audio capture failed", exc_info=True)
        finally:
            usable = len(buf) - len(buf) % FRAME_BYTES
            if usable:
                try:
                    self._write_chunk(rid, seq, bytes(buf[:usable]))
                    seq += 1
                except OSError:
                    log.warning("could not save the last chunk", exc_info=True)
            ended = datetime.now(timezone.utc).isoformat()
            try:
                loop.call_soon_threadsafe(self._captured, rid, seq, ended, error)
            except RuntimeError:  # loop closed (app quitting): resume_pending finishes it
                pass

    def _captured(self, rid: str, chunk_count: int, ended_at: str, error: str | None) -> None:
        """Event loop: the capture thread finished; the uploader may complete the recording."""
        self._update_meta(rid, done=True, chunk_count=chunk_count, ended_at=ended_at)
        if error:
            self.last_error = error
        self._wake.set()

    async def stop(self) -> dict[str, Any]:
        """Stop capturing; the upload (and completion) finishes in the background."""
        async with self._lock:
            if self._active is None:
                raise RecorderError("not recording")
            return await self._stop_locked()

    async def _stop_locked(self) -> dict[str, Any]:
        assert self._active is not None
        rid = self._active["id"]
        self._stop.set()
        thread, source = self._thread, self._source
        if thread is not None:
            await asyncio.to_thread(thread.join, 10)
        if source is not None:
            try:
                source.stop()
            except Exception:  # noqa: S110 - best effort
                pass
        self._active = self._thread = self._source = None
        await asyncio.sleep(0)  # let _captured (scheduled by the thread) run
        self._wake.set()
        log.info("recording stopped", extra={"recording": rid})
        return {**self.status(), "recording_id": rid}

    async def cancel(self) -> dict[str, Any]:
        """Stop and throw the recording away, here and on the server."""
        rid = self._active["id"] if self._active else None
        if rid is None:
            raise RecorderError("not recording")
        await self.stop()
        shutil.rmtree(self._dir(rid), ignore_errors=True)
        await self._discard_on_server(rid)
        return self.status()

    async def shutdown(self) -> None:
        """App quitting: stop capturing; the spool is uploaded at the next start."""
        if self._active is not None:
            try:
                await self.stop()
            except RecorderError:
                pass
        if self._uploader is not None:
            self._uploader.cancel()

    async def forget(self) -> None:
        """The computer is being signed out: stop, discard unfinished recordings on the server
        (best effort; a removed device can't), and delete everything spooled here."""
        rids = [d.name for d in self._spools()]
        if self._active is not None:
            rids.append(self._active["id"])
        await self.shutdown()
        for rid in dict.fromkeys(rids):
            await self._discard_on_server(rid)
        shutil.rmtree(self._root, ignore_errors=True)
        shutil.rmtree(self._failed, ignore_errors=True)

    # --- "catch me up" ---------------------------------------------------------------
    async def catch_up(self, minutes: int) -> str:
        """Ask the server to transcribe and summarise the last `minutes` of this recording.
        Returns a job id to poll with catch_up_result()."""
        if self._active is None or not self._capturing():
            raise RecorderError("not recording")
        rid = self._active["id"]
        r, _ = await self.runtime.client._device_request(
            "POST", f"/api/v1/devices/recordings/{rid}/catch-up", json={"minutes": minutes}
        )
        if r.status_code != 202:
            raise RecorderError(f"the server couldn't catch you up ({r.status_code})")
        return str(r.json()["job_id"])

    async def catch_up_result(self, job_id: str) -> dict[str, Any]:
        import uuid as _uuid

        _uuid.UUID(job_id)  # only ids we were given; raises ValueError otherwise
        r, _ = await self.runtime.client._device_request(
            "GET", f"/api/v1/devices/recordings/catch-up/{job_id}"
        )
        if r.status_code != 200:
            raise RecorderError(f"no such catch-up ({r.status_code})")
        return dict(r.json())

    async def _discard_on_server(self, rid: str) -> None:
        try:
            await asyncio.wait_for(
                self.runtime.client._device_request("DELETE", f"/api/v1/devices/recordings/{rid}"),
                timeout=20,
            )
        except Exception:
            log.warning("could not discard the recording on the server", exc_info=True)

    # --- upload ----------------------------------------------------------------------
    def _ensure_uploader(self) -> None:
        self._event_loop = asyncio.get_running_loop()
        if self._uploader is None or self._uploader.done():
            self._uploader = asyncio.create_task(self._upload_loop(), name="cos-recorder-upload")

    def resume_pending(self) -> None:
        """At startup: finish uploading recordings left over from the last run."""
        spools = self._spools()
        for d in spools:
            meta = self._load_meta(d.name) or {}
            if not meta.get("done"):  # the app quit mid-recording: close what was captured
                chunks = self._pending(d.name)
                # Uploaded chunks are deleted locally, so count them from meta as well.
                count = max(int(meta.get("uploaded", 0)), (max(chunks) + 1) if chunks else 0)
                self._update_meta(d.name, done=True, chunk_count=count, ended_at=None)
        if spools:
            self._ensure_uploader()

    async def _upload_loop(self) -> None:
        from cos_runtime.client import Revoked

        failures = 0
        while True:
            try:
                progressed = await self._upload_round()
                failures = 0
            except Revoked:
                self.last_error = "this computer is no longer signed in"
                return
            except Exception as exc:
                failures += 1
                self.last_error = f"upload paused: {exc}"
                delay = RETRY_DELAYS[min(failures, len(RETRY_DELAYS)) - 1]
                await asyncio.sleep(delay)
                continue
            if progressed:
                continue
            if self._active is None and not self._spools():
                return  # nothing left; a new recording starts a new uploader
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    async def _upload_round(self) -> bool:
        """One step for every spooled recording. A recording that can't progress right now
        doesn't hold up the others; the first transient error is re-raised (for backoff) after
        all of them had their turn."""
        from cos_runtime.client import Revoked

        progressed, transient = False, None
        for d in sorted(self._spools(), key=lambda p: p.stat().st_mtime):
            try:
                progressed = await self._upload_one(d.name) or progressed
            except Revoked:
                raise
            except Exception as exc:
                transient = transient or exc
        if transient is not None and not progressed:
            raise transient
        return progressed

    async def _upload_one(self, rid: str) -> bool:
        """Upload one chunk of `rid`, or complete it. True if anything happened."""
        for seq in self._pending(rid):
            pcm = await asyncio.to_thread(self._read_chunk, rid, seq)
            r, _ = await self.runtime.client._device_request(
                "PUT", f"/api/v1/devices/recordings/{rid}/chunks/{seq}", content=pcm
            )
            if r.status_code == 200:
                (self._dir(rid) / f"{seq:06d}.chunk").unlink(missing_ok=True)
                uploaded = int((self._load_meta(rid) or {}).get("uploaded", 0))
                self._update_meta(rid, uploaded=max(uploaded, seq + 1))
                return True
            if r.status_code in (404, 409):  # discarded or deleted on the server
                shutil.rmtree(self._dir(rid), ignore_errors=True)
                return True
            if 400 <= r.status_code < 500 and r.status_code != 429:
                self._set_aside(rid, f"the server refused part {seq} ({r.status_code})")
                return True
            raise RecorderError(f"chunk upload failed ({r.status_code})")
        meta = self._load_meta(rid) or {}
        if not meta.get("done"):
            return False  # still recording
        count = int(meta.get("chunk_count") or 0)
        if count == 0:
            if int(meta.get("uploaded", 0)) == 0:  # nothing was ever captured
                await self._discard_on_server(rid)
                shutil.rmtree(self._dir(rid), ignore_errors=True)
                return True
            count = int(meta["uploaded"])
        r, _ = await self.runtime.client._device_request(
            "POST",
            f"/api/v1/devices/recordings/{rid}/complete",
            json={"chunk_count": count, "ended_at": meta.get("ended_at")},
        )
        if r.status_code in (200, 404):
            shutil.rmtree(self._dir(rid), ignore_errors=True)
            if self.last_error and self.last_error.startswith("upload paused"):
                self.last_error = None
            return True
        if 400 <= r.status_code < 500 and r.status_code != 429:
            self._set_aside(rid, f"the server refused to finish it ({r.status_code})")
            return True
        raise RecorderError(f"finishing the upload failed ({r.status_code})")
