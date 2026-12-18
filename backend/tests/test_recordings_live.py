"""Faster meeting transcripts: desktop recordings transcribed while they are recorded (windows cut
at quiet moments, stored, merged on completion, with a full-transcription fallback), uploads on
the fast model, 2 GB uploads streamed to disk, and the compact audio copy kept after an upload."""

from __future__ import annotations

import io
import os
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import Recording, RecordingWindow, SourceItem
from app.db.session import get_sessionmaker
from app.recordings import service, stt
from app.recordings.stt import Prompt, Segment
from tests.test_phase6_tasks_devices import _pair
from tests.test_recordings import ItemsChanged

RATE = 16_000
CHUNK_SECONDS = 30
WINDOW = 40  # seconds per live window in these tests (production: 240)


class ToneEngine:
    """A fake speech-to-text engine for synthetic audio: every tone burst is a "word" named after
    its frequency, timed on a 10 ms grid, so the same audio always gives the same words wherever a
    window starts (as long as no burst is cut in two)."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, Prompt | None]] = []

    def transcribe(
        self, samples: np.ndarray, sample_rate: int, prompt: Prompt | None = None
    ) -> list[Segment]:
        assert sample_rate == RATE and samples.dtype == np.float32 and samples.ndim == 1
        self.calls.append((samples.size, prompt))
        hop = RATE // 100
        n = samples.size // hop
        rms = np.sqrt(np.mean(np.square(samples[: n * hop].reshape(n, hop)), axis=1))
        on = rms > 0.01
        out: list[Segment] = []
        i = 0
        while i < n:
            if not on[i]:
                i += 1
                continue
            j = i
            while j < n and on[j]:
                j += 1
            burst = samples[i * hop : j * hop]
            freq = np.argmax(np.abs(np.fft.rfft(burst))) * RATE / burst.size
            out.append(Segment(i * hop / RATE, j * hop / RATE, f"w{int(round(freq / 50) * 50)}"))
            i = j
        return out


def tone_audio(seconds: int, seed: int = 7) -> tuple[bytes, list[tuple[float, float]]]:
    """Stereo int16 PCM: tone bursts ("words", 0.3-0.9 s) on the microphone or the system channel,
    separated by 0.25-0.7 s of faint noise. Returns (pcm, burst spans in seconds)."""
    rng = np.random.default_rng(seed)
    n = seconds * RATE
    pcm = rng.normal(0, 0.002, size=(n, 2))
    spans: list[tuple[float, float]] = []
    t = 0.5
    while t < seconds - 1.5:
        dur, gap = rng.uniform(0.3, 0.9), rng.uniform(0.25, 0.7)
        freq = int(rng.choice(np.arange(300, 3000, 50)))
        ch = int(rng.integers(0, 2))
        a, b = int(t * RATE), int((t + dur) * RATE)
        tone = np.sin(2 * np.pi * freq * np.arange(b - a) / RATE)
        pcm[a:b, ch] += 0.5 * tone
        pcm[a:b, 1 - ch] += 0.03 * tone  # each side hears the other a little
        spans.append((t, t + dur))
        t += dur + gap
    return (np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes(), spans


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "documents_dir", str(tmp_path / "data"))
    monkeypatch.setattr(s, "stt_live", True)
    monkeypatch.setattr(s, "stt_live_window_seconds", WINDOW)
    monkeypatch.setattr(s, "stt_live_cut_search_seconds", 10)
    engine = ToneEngine()
    stt.set_engine(engine)
    yield engine
    stt.set_engine(None)


@pytest.fixture
def queued(monkeypatch):
    calls: dict[str, list[str]] = {"final": [], "live": []}

    async def fake_queue(rec):
        calls["final"].append(str(rec.id))

    async def fake_queue_live(rec):
        calls["live"].append(str(rec.id))

    monkeypatch.setattr("app.api.v1.recordings._queue", fake_queue)
    monkeypatch.setattr("app.api.v1.recordings._queue_live", fake_queue_live)
    return calls


async def _start(client, token, started_at: datetime) -> str:
    r = await client.post(
        "/api/v1/devices/recordings",
        json={"started_at": started_at.isoformat(), "channels": 2},
        headers={"authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _put(client, token, rid: str, seq: int, data: bytes) -> None:
    r = await client.put(
        f"/api/v1/devices/recordings/{rid}/chunks/{seq}",
        content=data,
        headers={"authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text


def _chunks(pcm: bytes) -> list[bytes]:
    size = CHUNK_SECONDS * RATE * 4
    return [pcm[i : i + size] for i in range(0, len(pcm), size)]


async def _live(rid: str) -> dict:
    async with get_sessionmaker()() as db:
        return await service.transcribe_live(db, uuid.UUID(rid))


async def _finish(client, token, rid: str, count: int) -> tuple[dict, str]:
    r = await client.post(
        f"/api/v1/devices/recordings/{rid}/complete",
        json={"chunk_count": count},
        headers={"authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    async with get_sessionmaker()() as db:
        result = await service.transcribe(db, uuid.UUID(rid), ItemsChanged())
        rec = await db.get(Recording, uuid.UUID(rid))
        assert rec.status == "done", rec.error
        item = await db.get(SourceItem, rec.transcript_item_id)
        return result, item.body_text


async def _windows(rid: str) -> list[RecordingWindow]:
    async with get_sessionmaker()() as db:
        return list(
            await db.scalars(
                select(RecordingWindow)
                .where(RecordingWindow.recording_id == uuid.UUID(rid))
                .order_by(RecordingWindow.start_frame)
            )
        )


async def _full_transcript(client, token, pcm: bytes, started_at: datetime) -> str:
    """The transcript made the old way: everything transcribed after the recording ends."""
    rid = await _start(client, token, started_at)
    chunks = _chunks(pcm)
    for seq, data in enumerate(chunks):
        await _put(client, token, rid, seq, data)
    _result, body = await _finish(client, token, rid, len(chunks))
    return body


async def _recorded_live(client, token, queued, pcm: bytes, started_at: datetime) -> str:
    """Upload chunk by chunk, running each live job the uploads queue (still recording)."""
    rid = await _start(client, token, started_at)
    for seq, data in enumerate(_chunks(pcm)):
        await _put(client, token, rid, seq, data)
        while rid in queued["live"]:
            queued["live"].remove(rid)
            await _live(rid)
    return rid


# --- transcription while recording -----------------------------------------------------------


async def test_live_windows_give_the_same_transcript_as_a_full_run(client, login, queued, storage):
    _d, _k, token, _ = await _pair(client, login)
    pcm, spans = tone_audio(170)
    full = await _full_transcript(client, token, pcm, datetime(2033, 1, 10, 9, tzinfo=timezone.utc))
    assert storage.calls[-1][0] == 170 * RATE  # one pass over the whole recording
    assert "w" in full and full.count("\n") > 5

    rid = await _recorded_live(
        client, token, queued, pcm, datetime(2033, 1, 11, 9, tzinfo=timezone.utc)
    )
    windows = await _windows(rid)
    # 170 s in 40 s windows: four complete windows while recording, the rest left for the end.
    assert len(windows) == 4 and windows[0].start_frame == 0
    for prev, nxt in zip(windows, windows[1:], strict=False):
        assert nxt.start_frame == prev.end_frame
    for w in windows:
        length = (w.end_frame - w.start_frame) / RATE
        assert WINDOW - 10 <= length <= WINDOW
        # Cut at a quiet moment: never inside a word.
        cut = w.end_frame / RATE
        assert not any(a < cut < b for a, b in spans), cut
    # Each window after the first is told how the previous one ended.
    live_prompts = [p for _n, p in storage.calls[-4:]]
    first_words = [s[2] for s in windows[0].segments][-3:]
    assert live_prompts[1] is not None and live_prompts[1].text.endswith(" ".join(first_words))

    before = len(storage.calls)
    result, body = await _finish(client, token, rid, len(_chunks(pcm)))
    assert result["live_windows"] == 4
    tail = [n for n, _p in storage.calls[before:]]
    assert tail == [170 * RATE - windows[-1].end_frame]  # only the audio after the last window
    assert body == full  # same words, same times, same speakers (labelled on the full audio)
    assert await _windows(rid) == []  # the partial transcript is cleared once stored


async def test_live_job_waits_for_whole_windows_and_is_idempotent(
    client, login, queued, storage, monkeypatch
):
    _d, _k, token, _ = await _pair(client, login)
    pcm, _spans = tone_audio(100, seed=3)
    rid = await _start(client, token, datetime(2033, 2, 1, 9, tzinfo=timezone.utc))
    chunks = _chunks(pcm)
    await _put(client, token, rid, 0, chunks[0])
    assert queued["live"] == []  # 30 s: no complete window yet
    assert await _live(rid) == {"windows": 0} and storage.calls == []
    await _put(client, token, rid, 2, chunks[2])  # out of order: 0 and 2, a gap at 1
    assert await _live(rid) == {"windows": 0}  # only gapless audio counts
    await _put(client, token, rid, 1, chunks[1])
    assert queued["live"] == [rid, rid]  # crossed 40 s and 80 s
    assert (await _live(rid))["windows"] == 2
    assert (await _live(rid))["windows"] == 0  # a duplicate job finds nothing left to do
    assert len(await _windows(rid)) == 2
    calls = len(storage.calls)
    # Off: chunks queue nothing and a queued job does nothing.
    monkeypatch.setattr(get_settings(), "stt_live", False)
    await _put(client, token, rid, 3, chunks[3])  # crosses 120 s
    assert queued["live"] == [rid, rid]
    assert await _live(rid) == {"skipped": "off"}
    assert len(storage.calls) == calls


async def test_one_job_per_recording_at_a_time(client, login, queued, storage, monkeypatch):
    _d, _k, token, _ = await _pair(client, login)
    pcm, _spans = tone_audio(90, seed=5)
    rid = await _start(client, token, datetime(2033, 3, 1, 9, tzinfo=timezone.utc))
    for seq, data in enumerate(_chunks(pcm)):
        await _put(client, token, rid, seq, data)
    async with get_sessionmaker()() as db:
        async with service.stt_lock(db, uuid.UUID(rid)) as got:
            assert got
            assert await _live(rid) == {"skipped": "busy"}
            # The final job waits (briefly here), then goes ahead without the live job.
            monkeypatch.setattr(service, "LIVE_LOCK_WAIT", 0.2)
            result, _body = await _finish(client, token, rid, len(_chunks(pcm)))
            assert result["turns"] > 0 and "live_windows" not in result
    # Once the final job has claimed the recording, a late live window isn't stored.
    async with get_sessionmaker()() as db:
        assert not await service.store_window(db, uuid.UUID(rid), 0, RATE, [], "m")


@pytest.mark.parametrize("damage", ["lost_last", "gap_at_start", "past_the_end", "bad_json"])
async def test_missing_or_inconsistent_partial_state_falls_back(
    client, login, queued, storage, damage
):
    """A worker that died mid-window leaves the windows before it (the end is redone); windows
    that don't tile the audio are ignored and everything is transcribed again."""
    _d, _k, token, _ = await _pair(client, login)
    pcm, _spans = tone_audio(130, seed=11)
    day = {"lost_last": 5, "gap_at_start": 6, "past_the_end": 7, "bad_json": 8}[damage]
    full = await _full_transcript(
        client, token, pcm, datetime(2033, 4, day, 9, tzinfo=timezone.utc)
    )
    rid = await _recorded_live(
        client, token, queued, pcm, datetime(2033, 4, day, 15, tzinfo=timezone.utc)
    )
    windows = await _windows(rid)
    assert len(windows) == 3
    async with get_sessionmaker()() as db:
        first, last = await db.merge(windows[0]), await db.merge(windows[-1])
        if damage == "lost_last":
            await db.delete(last)
        elif damage == "gap_at_start":
            await db.delete(first)
        elif damage == "past_the_end":
            last.end_frame = 999 * RATE
        else:
            first.segments = [["not", "a", "segment", "row"]]
        await db.commit()
    if damage == "gap_at_start":
        assert (await _live(rid))["skipped"] == "inconsistent"  # nothing more is added
    before = len(storage.calls)
    result, body = await _finish(client, token, rid, len(_chunks(pcm)))
    assert body == full
    sizes = [n for n, _p in storage.calls[before:]]
    if damage == "lost_last":
        assert result["live_windows"] == 2 and sizes == [130 * RATE - windows[1].end_frame]
    else:
        assert "live_windows" not in result and sizes == [130 * RATE]
    assert await _windows(rid) == []


async def test_discarding_a_recording_clears_its_partial_transcript(client, login, queued, storage):
    _d, _k, token, _ = await _pair(client, login)
    pcm, _spans = tone_audio(90, seed=13)
    rid = await _recorded_live(
        client, token, queued, pcm, datetime(2033, 5, 1, 9, tzinfo=timezone.utc)
    )
    assert len(await _windows(rid)) == 2
    r = await client.delete(
        f"/api/v1/devices/recordings/{rid}", headers={"authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200
    assert await _windows(rid) == []
    # A live job that was mid-window when the recording was discarded stores nothing.
    async with get_sessionmaker()() as db:
        assert not await service.store_window(db, uuid.UUID(rid), 0, RATE, [], "m")
    assert await _live(rid) == {"skipped": "deleted"}
    assert await _windows(rid) == []

    # Deleting from the web, and the audio purge, clear it too.
    rid = await _recorded_live(
        client, token, queued, pcm, datetime(2033, 5, 2, 9, tzinfo=timezone.utc)
    )
    assert await _windows(rid)
    r = await client.delete(f"/api/v1/recordings/{rid}", headers={"x-csrf-token": login})
    assert r.status_code == 200 and await _windows(rid) == []
    rid = await _recorded_live(
        client, token, queued, pcm, datetime(2020, 5, 4, 9, tzinfo=timezone.utc)
    )
    assert await _windows(rid)
    async with get_sessionmaker()() as db:
        await service.purge_old_audio(db)
    assert await _windows(rid) == []


def test_quiet_cut_lands_in_the_pause():
    rng = np.random.default_rng(1)
    mono = (0.3 * rng.standard_normal(40 * RATE)).astype(np.float32)
    pause = slice(int(34.2 * RATE), int(34.6 * RATE))
    mono[pause] *= 0.001
    cut = service.quiet_cut(mono, 10 * RATE)
    assert pause.start < cut < pause.stop
    # No pause at all: still a cut inside the search span.
    cut = service.quiet_cut(np.ones(40 * RATE, dtype=np.float32), 10 * RATE)
    assert 30 * RATE <= cut <= 40 * RATE


def test_previous_text_is_added_to_the_prompt():
    assert stt.with_previous_text(None, "") is None
    base = Prompt("Meeting: Beta. Attendees: Ravi.", "Ravi")
    assert stt.with_previous_text(base, "  ") == base
    long = " ".join(f"word{i}" for i in range(100))
    p = stt.with_previous_text(base, long)
    assert p.text.startswith(base.text + " ") and p.text.endswith("word99")
    assert p.hotwords == "Ravi"
    tail = p.text[len(base.text) + 1 :]
    assert len(tail) <= stt.PREVIOUS_TEXT_MAX_CHARS and tail.startswith("word")


# --- models ----------------------------------------------------------------------------------


def test_one_model_in_memory_at_a_time(monkeypatch):
    loaded: list[str] = []

    class Fake:
        def __init__(self, model, compute_type, threads, language, beam_size=1):
            # The previous model has been let go before this one is built.
            assert stt._engine is None
            loaded.append(model)
            self.model = model

    monkeypatch.setattr(stt, "FasterWhisperEngine", Fake)
    stt.set_engine(None)
    try:
        small = stt.get_engine("small")
        assert stt.get_engine("small") is small and loaded == ["small"]
        big = stt.get_engine()  # stt_model
        assert big.model == "large-v3-turbo" and stt.get_engine("large-v3-turbo") is big
        assert stt.get_engine("small").model == "small"
        assert loaded == ["small", "large-v3-turbo", "small"]
    finally:
        stt.set_engine(None)
    s = get_settings()
    assert type(s).model_fields["stt_upload_model"].default == "small"
    monkeypatch.setattr(s, "stt_upload_model", "")
    assert stt.upload_model() == s.stt_model


async def test_uploads_use_the_upload_model_and_desktop_the_accurate_one(
    client, login, queued, storage, monkeypatch
):
    asked: list[str | None] = []
    real = service.get_engine

    def spy(model=None):
        asked.append(model)
        return real(model)

    monkeypatch.setattr(service, "get_engine", spy)
    pcm, _spans = tone_audio(20, seed=2)
    mono = service.mix_down(np.frombuffer(pcm, dtype="<i2").reshape(-1, 2))
    monkeypatch.setattr(service, "decode_upload", lambda src, max_seconds: (mono, False))
    monkeypatch.setattr(service, "compact_audio", lambda samples: None)
    r = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("call.mp4", b"\0" * 1000, "video/mp4")},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 201, r.text
    async with get_sessionmaker()() as db:
        result = await service.transcribe(db, uuid.UUID(r.json()["id"]), ItemsChanged())
    assert result["turns"] >= 1 and asked == ["small"]

    _d, _k, token, _ = await _pair(client, login)
    asked.clear()
    await _full_transcript(client, token, pcm, datetime(2033, 6, 1, 9, tzinfo=timezone.utc))
    assert asked == ["large-v3-turbo"]


# --- uploads: 2 GB, streamed, decoded from disk -----------------------------------------------


async def test_large_upload_is_streamed_to_chunks_and_decoded_from_disk(
    client, login, queued, storage, monkeypatch, tmp_path
):
    from app.api.v1 import recordings as api

    assert api.UPLOAD_MAX_BYTES == 2 * 1024**3
    monkeypatch.setattr(api, "UPLOAD_PART_BYTES", 1000)  # many chunks from a small file
    original = os.urandom(10_500)
    seen: dict[str, object] = {}

    def decode_from_disk(src, max_seconds):
        assert isinstance(src, str | os.PathLike), "decoded from a file, not bytes in memory"
        path = Path(src)
        seen["path"], seen["data"] = path, path.read_bytes()
        assert path.parent == tmp_path / "data" / ".tmp"
        assert path.stat().st_mode & 0o077 == 0  # private to the service
        return np.zeros(3 * RATE, dtype=np.float32), False

    monkeypatch.setattr(service, "decode_upload", decode_from_disk)
    monkeypatch.setattr(service, "compact_audio", lambda samples: None)
    # The web app sends the file first and the title after it.
    r = await client.post(
        "/api/v1/recordings/upload",
        files=[
            ("file", ("board-meeting.mov", original, "video/quicktime")),
            ("title", (None, "Board meeting")),
            ("started_at", (None, "2033-07-01T10:00:00+05:30")),
        ],
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["title"] == "Board meeting" and body["started_at"] == "2033-07-01T04:30:00+00:00"
    rid = uuid.UUID(body["id"])
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, rid)
        assert sorted(rec.chunks) == list(range(11)) and rec.media_type == "video/quicktime"
        await service.transcribe(db, rid, ItemsChanged())
    assert seen["data"] == original
    assert not seen["path"].exists()  # the decrypted copy is gone
    audio = await client.get(f"/api/v1/recordings/{rid}/audio")
    assert audio.content == original and audio.headers["content-type"] == "video/quicktime"


async def test_upload_limits_and_bad_forms(client, login, queued, tmp_path, monkeypatch):
    from app.api.v1 import recordings as api

    monkeypatch.setattr(api, "UPLOAD_PART_BYTES", 1000)
    monkeypatch.setattr(api, "UPLOAD_MAX_BYTES", 5000)
    csrf = {"x-csrf-token": login}
    before = (await client.get("/api/v1/recordings")).json()["recordings"]
    too_big = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("long.mp4", b"\1" * 6000, "video/mp4")},
        headers=csrf,
    )
    assert too_big.status_code == 413 and "files up to" in too_big.json()["detail"]
    # Nothing is left behind: no recording, no chunks.
    assert (await client.get("/api/v1/recordings")).json()["recordings"] == before
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))
    pdf = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("notes.pdf", b"%PDF-1.4", "application/pdf")},
        headers=csrf,
    )
    assert pdf.status_code == 415
    no_file = await client.post("/api/v1/recordings/upload", data={"title": "x"}, headers=csrf)
    assert no_file.status_code == 422
    empty = await client.post(
        "/api/v1/recordings/upload", files={"file": ("a.m4a", b"", "audio/mp4")}, headers=csrf
    )
    assert empty.status_code == 422
    long_title = await client.post(
        "/api/v1/recordings/upload",
        files=[("file", ("a.m4a", b"abc", "audio/mp4")), ("title", (None, "t" * 201))],
        headers=csrf,
    )
    assert long_title.status_code == 422
    bad_date = await client.post(
        "/api/v1/recordings/upload",
        files=[("file", ("a.m4a", b"abc", "audio/mp4")), ("started_at", (None, "soon"))],
        headers=csrf,
    )
    assert bad_date.status_code == 422
    # Refused after its chunks were stored: the recording and its chunks are removed.
    assert (await client.get("/api/v1/recordings")).json()["recordings"] == before
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))
    declared = await client.post(
        "/api/v1/recordings/upload",
        content=b"x",
        headers={
            **csrf,
            "content-type": "multipart/form-data; boundary=zz",
            "content-length": str(10**10),
        },
    )
    assert declared.status_code == 413


# --- the compact copy kept after an upload ---------------------------------------------------


async def test_transcribed_upload_keeps_a_compact_audio_copy(
    client, login, queued, storage, monkeypatch, tmp_path
):
    from app.api.v1 import recordings as api

    monkeypatch.setattr(api, "UPLOAD_PART_BYTES", 1000)
    monkeypatch.setattr(get_settings(), "recording_chunk_max_bytes", 4000)
    monkeypatch.setattr(
        service, "decode_upload", lambda src, max_seconds: (np.zeros(RATE, np.float32), False)
    )
    compact = b"compact-audio-" * 700  # 9800 bytes: 3 chunks of 4000
    monkeypatch.setattr(service, "compact_audio", lambda samples: (compact, "audio/mp4"))
    r = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("all-hands.mp4", os.urandom(25_000), "video/mp4")},
        headers={"x-csrf-token": login},
    )
    rid = uuid.UUID(r.json()["id"])
    folder = tmp_path / "data" / "recordings"
    assert len([p for p in folder.rglob("*") if p.is_file()]) == 25
    async with get_sessionmaker()() as db:
        await service.transcribe(db, rid, ItemsChanged())
        rec = await db.get(Recording, rid)
        assert rec.media_type == "audio/mp4" and sorted(rec.chunks) == [25, 26, 27]
        assert rec.bytes_received == len(compact)
    files = sorted(p.name for p in folder.rglob("*") if p.is_file())
    assert files == ["000025", "000026", "000027"]  # the video's chunks are gone
    audio = await client.get(f"/api/v1/recordings/{rid}/audio")
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/mp4"
    assert audio.content == compact
    part = await client.get(f"/api/v1/recordings/{rid}/audio", headers={"range": "bytes=3990-4010"})
    assert part.status_code == 206 and part.content == compact[3990:4011]


async def test_original_upload_kept_when_the_compact_copy_fails(
    client, login, queued, storage, monkeypatch, tmp_path
):
    from app.api.v1 import recordings as api

    monkeypatch.setattr(api, "UPLOAD_PART_BYTES", 1000)
    monkeypatch.setattr(get_settings(), "recording_chunk_max_bytes", 4000)
    monkeypatch.setattr(
        service, "decode_upload", lambda src, max_seconds: (np.zeros(RATE, np.float32), False)
    )
    monkeypatch.setattr(service, "compact_audio", lambda samples: (b"x" * 10_000, "audio/mp4"))
    real_write = service.write_file
    writes = {"n": 0}

    async def flaky_write(key, data):
        writes["n"] += 1
        if writes["n"] == 2:
            raise OSError("disk full")
        await real_write(key, data)

    original = os.urandom(3000)
    r = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("call.webm", original, "video/webm")},
        headers={"x-csrf-token": login},
    )
    rid = uuid.UUID(r.json()["id"])
    monkeypatch.setattr(service, "write_file", flaky_write)
    async with get_sessionmaker()() as db:
        result = await service.transcribe(db, rid, ItemsChanged())
        rec = await db.get(Recording, rid)
        assert rec.status == "done" and "turns" in result
        assert rec.media_type == "video/webm" and sorted(rec.chunks) == [0, 1, 2]
    folder = tmp_path / "data" / "recordings"
    assert sorted(p.name for p in folder.rglob("*") if p.is_file()) == [
        "000000",
        "000001",
        "000002",
    ]
    assert (await client.get(f"/api/v1/recordings/{rid}/audio")).content == original


# --- real decoding and encoding (needs PyAV, installed in the transcriber image) ---------------


def _wav(samples: np.ndarray, rate: int, channels: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((samples * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def test_decode_from_a_file_and_compact_copy_with_pyav(tmp_path):
    pytest.importorskip("av")
    t = np.arange(5 * 44_100) / 44_100
    tone = 0.3 * np.sin(2 * np.pi * 440 * t)
    path = tmp_path / "in.wav"
    path.write_bytes(_wav(np.stack([tone, tone], axis=1), 44_100, 2))
    mono, truncated = service.decode_upload(path, 60)
    assert not truncated and abs(mono.size - 5 * RATE) < RATE // 10
    assert 0.15 < float(np.sqrt(np.mean(mono**2))) < 0.25
    short, truncated = service.decode_upload(str(path), 2)
    assert truncated and short.size == 2 * RATE
    made = service.compact_audio(mono)
    assert made is not None
    data, media = made
    assert media in ("audio/mp4", "audio/flac") and len(data) < mono.size * 2 // 4
    out = tmp_path / ("out.m4a" if media == "audio/mp4" else "out.flac")
    out.write_bytes(data)
    again, _ = service.decode_upload(out, 60)
    assert abs(again.size - mono.size) < RATE // 5
