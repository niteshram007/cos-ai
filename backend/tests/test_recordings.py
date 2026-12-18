"""Meeting recordings (master plan phase 1): desktop upload, transcription into meetings,
speaker labels, playback, deletion and audio retention."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import AuditLog, Commitment, Meeting, Notification, Recording, SourceItem
from app.db.session import get_sessionmaker
from app.recordings import service, stt
from app.recordings.stt import Segment
from tests.test_phase6_tasks_devices import _pair

RATE = 16_000
SECOND = RATE * 2 * 2  # bytes per second of 16-bit stereo


class FakeEngine:
    """Returns fixed segments: 0-2 s spoken into the microphone, 2-4 s heard from the call."""

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, samples: np.ndarray, sample_rate: int) -> list[Segment]:
        self.calls += 1
        assert sample_rate == RATE and samples.dtype == np.float32 and samples.ndim == 1
        return [
            Segment(0.0, 2.0, "Let's ship the beta on Friday."),
            Segment(2.0, 4.0, "Agreed, I'll send the release notes."),
        ]


def stereo_pcm(seconds: int = 4) -> bytes:
    """Mic loud in the first half, system audio loud in the second (int16 little-endian)."""
    t = np.arange(seconds * RATE) / RATE
    tone = np.sin(2 * np.pi * 220 * t)
    half = seconds * RATE // 2
    mic = np.where(np.arange(t.size) < half, 0.5, 0.05) * tone
    system = np.where(np.arange(t.size) < half, 0.05, 0.5) * tone
    pcm = (np.stack([mic, system], axis=1) * 32767).astype("<i2")
    return pcm.tobytes()


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "data"))
    engine = FakeEngine()
    stt.set_engine(engine)
    yield engine
    stt.set_engine(None)


@pytest.fixture
def queued(monkeypatch):
    calls: list[str] = []

    async def fake_queue(rec):
        calls.append(str(rec.id))

    monkeypatch.setattr("app.api.v1.recordings._queue", fake_queue)
    return calls


class ItemsChanged:
    def __init__(self) -> None:
        self.calls: list[tuple[uuid.UUID, list[uuid.UUID]]] = []

    async def __call__(self, principal_id, item_ids) -> None:
        self.calls.append((principal_id, list(item_ids)))


async def _record(client, token, *, started_at: datetime, title: str | None = None) -> str:
    """Start a desktop recording, upload 4 s of audio as 4 chunks (out of order + a retry)."""
    auth = {"authorization": f"Bearer {token}"}
    r = await client.post(
        "/api/v1/devices/recordings",
        json={"started_at": started_at.isoformat(), "title": title, "channels": 2},
        headers=auth,
    )
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    pcm = stereo_pcm()
    for seq in (2, 0, 3, 1, 1):  # out of order, chunk 1 retried
        r = await client.put(
            f"/api/v1/devices/recordings/{rid}/chunks/{seq}",
            content=pcm[seq * SECOND : (seq + 1) * SECOND],
            headers=auth,
        )
        assert r.status_code == 200, r.text
    assert r.json() == {"seq": 1, "stored": False, "chunks": 4}
    return rid


async def _complete(client, token, rid, count=4):
    return await client.post(
        f"/api/v1/devices/recordings/{rid}/complete",
        json={"chunk_count": count},
        headers={"authorization": f"Bearer {token}"},
    )


async def _calendar_event(principal_id, start, end, subject="Beta launch sync") -> uuid.UUID:
    async with get_sessionmaker()() as db:
        event = SourceItem(
            principal_id=principal_id,
            source="calendar",
            external_id=f"evt-{uuid.uuid4()}",
            occurred_at=start,
            ends_at=end,
            subject=subject,
            content_hash="0" * 64,
            extra={},
        )
        db.add(event)
        await db.commit()
        return event.id


async def _transcribe(rid: str) -> tuple[dict, ItemsChanged]:
    changed = ItemsChanged()
    async with get_sessionmaker()() as db:
        result = await service.transcribe(db, uuid.UUID(rid), changed)
    return result, changed


# --- upload ----------------------------------------------------------------------------------


async def test_device_upload_complete_and_queue(client, login, queued):
    _device_id, _key, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))

    r = await _complete(client, token, rid, count=5)
    assert r.status_code == 409 and "missing chunks: [4]" in r.json()["detail"]
    r = await _complete(client, token, rid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "uploaded" and body["duration_seconds"] == 4
    assert queued == [rid]
    # Completing again is harmless and doesn't queue twice; a late chunk is refused.
    assert (await _complete(client, token, rid)).status_code == 200
    assert queued == [rid]
    r = await client.put(
        f"/api/v1/devices/recordings/{rid}/chunks/4",
        content=b"\0" * 4,
        headers={"authorization": f"Bearer {token}"},
    )
    assert r.status_code == 409


async def test_chunks_are_encrypted_at_rest(client, login, queued, tmp_path):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    files = sorted((tmp_path / "data" / "recordings").rglob("00000*"))
    assert len(files) == 4
    raw = files[0].read_bytes()
    assert raw.startswith(b"COSDOC1\n")
    assert stereo_pcm()[:SECOND][:64] not in raw
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        assert service._read_chunk(service.chunk_key(rec, 0)) == stereo_pcm()[:SECOND]


async def test_chunk_validation(client, login, queued):
    _d, _k, token, _ = await _pair(client, login)
    auth = {"authorization": f"Bearer {token}"}
    rid = (
        await client.post(
            "/api/v1/devices/recordings",
            json={"started_at": datetime.now(timezone.utc).isoformat()},
            headers=auth,
        )
    ).json()["id"]
    url = f"/api/v1/devices/recordings/{rid}/chunks"
    assert (await client.put(f"{url}/0", content=b"\0" * 3, headers=auth)).status_code == 422
    assert (await client.put(f"{url}/-1", content=b"\0" * 4, headers=auth)).status_code == 422
    assert (await client.put(f"{url}/999999", content=b"\0" * 4, headers=auth)).status_code == 422
    big = b"\0" * (get_settings().recording_chunk_max_bytes + 4)
    assert (await client.put(f"{url}/0", content=big, headers=auth)).status_code == 413
    assert (await client.put(f"{url}/0", content=b"", headers=auth)).status_code == 413
    # Only 16 kHz is accepted.
    r = await client.post(
        "/api/v1/devices/recordings",
        json={"started_at": datetime.now(timezone.utc).isoformat(), "sample_rate": 44100},
        headers=auth,
    )
    assert r.status_code == 422


async def test_access_control(client, login, queued, principal):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    # No token / another device: not found or unauthorised.
    r = await client.put(f"/api/v1/devices/recordings/{rid}/chunks/5", content=b"\0" * 4)
    assert r.status_code == 401
    _d2, _k2, other_token, _ = await _pair(client, login)
    r = await client.put(
        f"/api/v1/devices/recordings/{rid}/chunks/5",
        content=b"\0" * 4,
        headers={"authorization": f"Bearer {other_token}"},
    )
    assert r.status_code == 404
    # Another principal's recording is invisible to this user.
    async with get_sessionmaker()() as db:
        from app.auth.principals import upsert_principal

        other = await upsert_principal(
            db,
            tenant_id="11111111-1111-1111-1111-111111111111",
            aad_object_id=f"oid-{uuid.uuid4()}",
            email="someone.else@contoso.example",
            display_name="Someone Else",
        )
        foreign = Recording(
            principal_id=other.id,
            origin="desktop",
            status="done",
            started_at=datetime.now(timezone.utc),
            chunks=[0],
        )
        db.add(foreign)
        await db.commit()
        foreign_id = foreign.id
    assert (await client.get(f"/api/v1/recordings/{foreign_id}")).status_code == 404
    assert (await client.get(f"/api/v1/recordings/{foreign_id}/audio")).status_code == 404
    r = await client.delete(f"/api/v1/recordings/{foreign_id}", headers={"x-csrf-token": login})
    assert r.status_code == 404
    listed = (await client.get("/api/v1/recordings")).json()["recordings"]
    assert [x["id"] for x in listed] == [rid]


# --- transcription ---------------------------------------------------------------------------


async def test_transcribe_links_calendar_meeting_and_labels_speakers(
    client, login, queued, principal, storage
):
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    event_id = await _calendar_event(
        principal.id, now - timedelta(minutes=70), now - timedelta(minutes=10)
    )
    rid = await _record(client, token, started_at=now - timedelta(minutes=60))
    assert (await _complete(client, token, rid)).status_code == 200

    result, changed = await _transcribe(rid)
    assert result["turns"] == 2 and storage.calls == 1
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        assert rec.status == "done" and rec.transcript_item_id is not None
        item = await db.get(SourceItem, rec.transcript_item_id)
        assert item.source == "transcript" and item.external_id == f"recording:{rid}"
        lines = item.body_text.splitlines()
        assert lines[0] == "[00:00] Test CEO: Let's ship the beta on Friday."
        assert lines[1] == "[00:02] Other participants: Agreed, I'll send the release notes."
        meeting = await db.get(Meeting, rec.meeting_id)
        assert meeting.calendar_item_id == event_id
        assert meeting.transcript_status == "available"
        assert rec.transcript_item_id in meeting.transcript_item_ids
        actions = [
            a.action for a in await db.scalars(select(AuditLog).where(AuditLog.target == rid))
        ]
        assert {"recording.started", "recording.transcribed"} <= set(actions)
    # Hand-off to embeddings / extraction / digest happened after commit.
    assert changed.calls and rec.transcript_item_id in changed.calls[0][1]

    # Idempotent: a second run (redelivered task) does nothing; completing again is harmless.
    again, _ = await _transcribe(rid)
    assert again == {"skipped": "done"} and storage.calls == 1
    assert (await _complete(client, token, rid)).status_code == 200

    detail = (await client.get(f"/api/v1/meetings/{event_id}")).json()
    assert detail["source"] == "calendar"
    assert detail["recordings"][0]["id"] == rid and detail["recordings"][0]["has_audio"]
    assert "Let's ship the beta" in detail["transcripts"][0]["text"]
    assert detail["transcripts"][0]["recording_id"] == rid


async def test_unscheduled_conversation_becomes_its_own_meeting(client, login, queued):
    _d, _k, token, _ = await _pair(client, login)
    start = datetime.now(timezone.utc) - timedelta(hours=2)
    rid = await _record(client, token, started_at=start, title="Hallway chat with Asha")
    assert (await _complete(client, token, rid)).status_code == 200
    await _transcribe(rid)

    past = (await client.get("/api/v1/meetings", params={"when": "past", "days": 1})).json()
    adhoc = [m for m in past["meetings"] if m["source"] == "adhoc_meeting"]
    assert len(adhoc) == 1 and adhoc[0]["subject"] == "Hallway chat with Asha"
    assert adhoc[0]["transcript_status"] == "available"
    detail = (await client.get(f"/api/v1/meetings/{adhoc[0]['id']}")).json()
    assert detail["recordings"][0]["id"] == rid


async def test_failed_transcription_is_recorded(client, login, queued, storage):
    class Broken:
        def transcribe(self, samples, sample_rate):
            raise RuntimeError("model unavailable")

    stt.set_engine(Broken())
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    await _complete(client, token, rid)
    with pytest.raises(RuntimeError):
        await _transcribe(rid)
    assert (await client.get(f"/api/v1/recordings/{rid}")).json()["status"] == "failed"
    # The task's retry (retry=True) with a working engine succeeds.
    stt.set_engine(storage)
    async with get_sessionmaker()() as db:
        result = await service.transcribe(db, uuid.UUID(rid), ItemsChanged(), retry=True)
    assert result["turns"] == 2


# --- playback, deletion, retention -----------------------------------------------------------


async def test_audio_playback_is_wav(client, login, queued):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    assert (
        await client.get(f"/api/v1/recordings/{rid}/audio")
    ).status_code == 404  # still recording
    await _complete(client, token, rid)
    r = await client.get(f"/api/v1/recordings/{rid}/audio")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF" and r.content[44:] == stereo_pcm()
    assert r.headers["cache-control"] == "private, no-store"


async def test_delete_removes_audio_transcript_and_extracted_items(client, login, queued, tmp_path):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(
        client, token, started_at=datetime.now(timezone.utc) - timedelta(hours=1), title="1:1"
    )
    await _complete(client, token, rid)
    await _transcribe(rid)
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        item_id, meeting_id = rec.transcript_item_id, rec.meeting_id
        db.add(
            Commitment(
                principal_id=rec.principal_id,
                description="Send the release notes",
                direction="owed_to_me",
                source_item_id=item_id,
            )
        )
        await db.commit()

    r = await client.delete(f"/api/v1/recordings/{rid}", headers={"x-csrf-token": login})
    assert r.status_code == 200
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))
    async with get_sessionmaker()() as db:
        assert await db.get(SourceItem, item_id) is None
        assert await db.get(Meeting, meeting_id) is None  # its stand-in event is gone too
        assert not list(
            await db.scalars(select(Commitment).where(Commitment.source_item_id == item_id))
        )
        rec = await db.get(Recording, uuid.UUID(rid))
        assert rec.status == "deleted" and rec.title is None
        assert await db.scalar(
            select(AuditLog).where(AuditLog.action == "recording.deleted", AuditLog.target == rid)
        )
    assert (await client.get(f"/api/v1/recordings/{rid}")).status_code == 404
    assert (await client.get("/api/v1/recordings")).json()["recordings"] == []


async def test_old_audio_is_purged_but_transcript_kept(client, login, queued, tmp_path):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc) - timedelta(days=40))
    await _complete(client, token, rid)
    await _transcribe(rid)
    async with get_sessionmaker()() as db:
        assert await service.purge_old_audio(db) >= 1  # other tests' leftovers too
        rec = await db.get(Recording, uuid.UUID(rid), populate_existing=True)
        assert rec.audio_deleted_at is not None and rec.transcript_item_id is not None
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))
    view = (await client.get(f"/api/v1/recordings/{rid}")).json()
    assert view["has_audio"] is False and view["status"] == "done"
    assert (await client.get(f"/api/v1/recordings/{rid}/audio")).status_code == 404


async def test_upload_a_file(client, login, queued, monkeypatch):
    monkeypatch.setattr(
        service,
        "decode_upload",
        lambda data, max_seconds: (np.zeros(4 * RATE, dtype=np.float32), False),
    )
    # The original is kept here (the compact copy has its own tests in test_recordings_live).
    monkeypatch.setattr(service, "compact_audio", lambda samples: None)
    r = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("interview.m4a", b"fake-audio-bytes" * 100, "audio/mp4")},
        data={"title": "Candidate interview"},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert r.json()["origin"] == "upload" and queued == [rid]
    result, _ = await _transcribe(rid)
    assert result["turns"] == 1  # no speaker labels on single-channel audio: turns merge
    audio = await client.get(f"/api/v1/recordings/{rid}/audio")
    assert (
        audio.headers["content-type"] == "audio/mp4" and audio.content == b"fake-audio-bytes" * 100
    )
    bad = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("notes.pdf", b"%PDF-1.4", "application/pdf")},
        headers={"x-csrf-token": login},
    )
    assert bad.status_code == 415


def test_upload_time_from_teams_and_zoom_file_names():
    now = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    teams = service.upload_time_from_name("Call with Chang-20261216_044639-Meeting Recording", now)
    assert teams == datetime(2026, 12, 16, 4, 46, 39, tzinfo=timezone.utc)
    zoom = service.upload_time_from_name("GMT20261217-150102_Recording_1920x1080.mp4", now)
    assert zoom == datetime(2026, 12, 17, 15, 1, 2, tzinfo=timezone.utc)
    for name in ("interview.m4a", "x-20261399_999999-Meeting Recording", "GMT20271217-150102"):
        assert service.upload_time_from_name(name, now) is None  # no date, invalid, future


async def test_uploads_are_not_filed_under_the_meeting_on_during_the_upload(
    client, login, queued, principal, monkeypatch
):
    monkeypatch.setattr(
        service,
        "decode_upload",
        lambda data, max_seconds: (np.zeros(4 * RATE, dtype=np.float32), False),
    )
    monkeypatch.setattr(service, "compact_audio", lambda samples: None)
    now = datetime.now(timezone.utc)
    # A meeting is going on while the person uploads an older call's recording.
    await _calendar_event(principal.id, now - timedelta(minutes=20), now + timedelta(minutes=10))
    # Its Teams name dates it; there was a meeting then too, and that's where it belongs.
    then = datetime(2026, 12, 16, 4, 46, 39, tzinfo=timezone.utc)
    then_event = await _calendar_event(
        principal.id, then, then + timedelta(minutes=30), "Chang 1:1"
    )

    async def upload(name: str) -> tuple[str, dict]:
        r = await client.post(
            "/api/v1/recordings/upload",
            files={"file": (f"{name}.mp4", b"fake-video-bytes" * 100, "video/mp4")},
            data={"title": name},
            headers={"x-csrf-token": login},
        )
        assert r.status_code == 201, r.text
        await _transcribe(r.json()["id"])
        return r.json()["id"], (await client.get(f"/api/v1/recordings/{r.json()['id']}")).json()

    rid, view = await upload("Call with Chang-20261216_044639-Meeting Recording")
    assert view["started_at"].startswith("2026-12-16T04:46:39")
    async with get_sessionmaker()() as db:
        meeting = await db.get(Meeting, uuid.UUID(view["meeting_id"]))
        assert meeting is not None and meeting.calendar_item_id == then_event

    # No date anywhere: its own entry under its title, not the meeting on now.
    rid, view = await upload("Board call")
    async with get_sessionmaker()() as db:
        meeting = await db.get(Meeting, uuid.UUID(view["meeting_id"]))
        event = await db.get(SourceItem, meeting.calendar_item_id)
        assert event.source == service.ADHOC_SOURCE and event.subject == "Board call"


async def test_recordings_can_be_turned_off(client, login, queued, monkeypatch):
    monkeypatch.setattr(get_settings(), "recordings_enabled", False)
    _d, _k, token, _ = await _pair(client, login)
    r = await client.post(
        "/api/v1/devices/recordings",
        json={"started_at": datetime.now(timezone.utc).isoformat()},
        headers={"authorization": f"Bearer {token}"},
    )
    assert r.status_code == 409  # never 403: the desktop would think it was signed out


# --- speaker labels --------------------------------------------------------------------------


def test_label_segments_and_turns():
    pcm = np.frombuffer(stereo_pcm(), dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768
    segs = [Segment(0, 1, "a"), Segment(1, 2, "b"), Segment(2.5, 4, "c")]
    labelled = stt.label_segments(segs, pcm, RATE, me="Me", others="Them")
    assert [s for s, _ in labelled] == ["Me", "Me", "Them"]
    turns = service.to_turns(labelled)
    assert [(t.speaker, t.start_seconds, t.text) for t in turns] == [
        ("Me", 0, "a b"),
        ("Them", 2, "c"),
    ]
    # Single-channel audio: no speakers; a long pause still starts a new turn.
    mono = stt.label_segments(
        [Segment(0, 1, "x"), Segment(5, 6, "y")], None, RATE, me="Me", others="Them"
    )
    assert [(t.speaker, t.text) for t in service.to_turns(mono)] == [(None, "x"), (None, "y")]


# --- review fixes: races, retries, playback, Teams, calendar ---------------------------------


async def test_delete_during_transcription_wins(client, login, queued):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc) - timedelta(hours=1))
    await _complete(client, token, rid)
    async with get_sessionmaker()() as db:
        assert await service.claim(db, uuid.UUID(rid))
        assert not await service.claim(db, uuid.UUID(rid))  # a duplicate delivery gets nothing
    # The user deletes it while speech-to-text runs; then the worker tries to store results.
    r = await client.delete(f"/api/v1/recordings/{rid}", headers={"x-csrf-token": login})
    assert r.status_code == 200
    async with get_sessionmaker()() as db:
        segments = [Segment(0, 2, "secret plan")]
        result = await service._store(db, uuid.UUID(rid), segments, None, 4.0, None, None)
        assert result == {"skipped": "deleted during transcription"}
        rec = await db.get(Recording, uuid.UUID(rid))
        assert rec.status == "deleted"
        assert not list(
            await db.scalars(select(SourceItem).where(SourceItem.external_id == f"recording:{rid}"))
        )
    again, _ = await _transcribe(rid)
    assert again == {"skipped": "deleted"}


async def test_failed_recording_only_retried_explicitly(client, login, queued, storage):
    class Broken:
        def transcribe(self, samples, sample_rate):
            raise RuntimeError("boom")

    stt.set_engine(Broken())
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    await _complete(client, token, rid)
    with pytest.raises(RuntimeError):
        await _transcribe(rid)
    stt.set_engine(storage)
    # A duplicate first delivery (e.g. the sweep) must not pick up a failed recording...
    skipped, _ = await _transcribe(rid)
    assert skipped == {"skipped": "failed"}
    # ...an explicit retry does.
    async with get_sessionmaker()() as db:
        result = await service.transcribe(db, uuid.UUID(rid), ItemsChanged(), retry=True)
    assert result["turns"] == 2


async def test_chunk_after_delete_is_refused_and_not_left_on_disk(client, login, queued, tmp_path):
    _d, _k, token, _ = await _pair(client, login)
    auth = {"authorization": f"Bearer {token}"}
    rid = (
        await client.post(
            "/api/v1/devices/recordings",
            json={"started_at": datetime.now(timezone.utc).isoformat()},
            headers=auth,
        )
    ).json()["id"]
    async with get_sessionmaker()() as db:
        stale = await db.get(Recording, uuid.UUID(rid))  # loaded before the delete
        await client.delete(f"/api/v1/recordings/{rid}", headers={"x-csrf-token": login})
        with pytest.raises(service.RecordingError) as err:
            await service.add_chunk(db, stale, 0, b"\0" * 4)
        assert err.value.status == 409
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))


async def test_audio_range_requests(client, login, queued):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc))
    await _complete(client, token, rid)
    full = (await client.get(f"/api/v1/recordings/{rid}/audio")).content
    size = len(full)
    assert size == 44 + 4 * SECOND and full[44:] == stereo_pcm()
    url = f"/api/v1/recordings/{rid}/audio"
    for rng, (a, b) in {
        "bytes=0-9": (0, 9),
        f"bytes={SECOND - 10}-{SECOND + 100}": (SECOND - 10, SECOND + 100),  # spans two chunks
        f"bytes={size - 50}-": (size - 50, size - 1),
        "bytes=-20": (size - 20, size - 1),
    }.items():
        r = await client.get(url, headers={"range": rng})
        assert r.status_code == 206, rng
        assert r.headers["content-range"] == f"bytes {a}-{b}/{size}"
        assert r.content == full[a : b + 1], rng
    assert (await client.get(url, headers={"range": f"bytes={size}-"})).status_code == 416


async def test_all_day_and_free_entries_are_not_matched(client, login, queued, principal):
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    async with get_sessionmaker()() as db:
        for extra in ({"is_all_day": True}, {"show_as": "free"}):
            db.add(
                SourceItem(
                    principal_id=principal.id,
                    source="calendar",
                    external_id=f"evt-{uuid.uuid4()}",
                    occurred_at=now - timedelta(hours=5),
                    ends_at=now + timedelta(hours=5),
                    subject="Public holiday" if "is_all_day" in extra else "Focus time",
                    content_hash="0" * 64,
                    extra=extra,
                )
            )
        await db.commit()
    rid = await _record(
        client, token, started_at=now - timedelta(minutes=30), title="Walk and talk"
    )
    await _complete(client, token, rid)
    await _transcribe(rid)
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        meeting = await db.get(Meeting, rec.meeting_id)
        event = await db.get(SourceItem, meeting.calendar_item_id)
        assert event.source == "adhoc_meeting"


async def test_teams_fetcher_still_looks_for_a_recorded_teams_meeting(
    client, login, queued, principal
):
    from types import SimpleNamespace

    from app.connectors.microsoft.transcripts import TranscriptConnector

    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    event_id = await _calendar_event(
        principal.id, now - timedelta(minutes=70), now - timedelta(minutes=10)
    )
    rid = await _record(client, token, started_at=now - timedelta(minutes=60))
    await _complete(client, token, rid)
    await _transcribe(rid)
    async with get_sessionmaker()() as db:
        meeting = await db.scalar(select(Meeting).where(Meeting.calendar_item_id == event_id))
        ctx = SimpleNamespace(db=db)
        assert meeting.transcript_status == "available"
        assert not await TranscriptConnector._has_teams_transcript(ctx, meeting)
        TranscriptConnector._set_status(meeting, "none")  # Teams gave up: keep "available"
        assert meeting.transcript_status == "available"
        teams = SourceItem(
            principal_id=principal.id,
            source="transcript",
            external_id="online-meeting-1:transcript-1",
            occurred_at=now,
            content_hash="1" * 64,
            extra={},
        )
        db.add(teams)
        await db.flush()
        meeting.transcript_item_ids = [*meeting.transcript_item_ids, teams.id]
        assert await TranscriptConnector._has_teams_transcript(ctx, meeting)
        await db.rollback()


async def test_delete_removes_digest_notification(client, login, queued, principal):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc) - timedelta(hours=1))
    await _complete(client, token, rid)
    await _transcribe(rid)
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        db.add(
            Notification(
                principal_id=principal.id,
                kind="digest_ready",
                title="Digest ready",
                body="We agreed to ship the beta on Friday.",
                dedupe_key=f"digest:{rec.meeting_id}:1",
            )
        )
        meeting_id = rec.meeting_id
        await db.commit()
    await client.delete(f"/api/v1/recordings/{rid}", headers={"x-csrf-token": login})
    async with get_sessionmaker()() as db:
        key = f"digest:{meeting_id}:%"
        assert not list(
            await db.scalars(select(Notification).where(Notification.dedupe_key.like(key)))
        )


async def test_abandoned_uploads_expire_and_their_audio_is_purged(client, login, queued, tmp_path):
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=datetime.now(timezone.utc) - timedelta(days=40))
    later = datetime.now(timezone.utc) + timedelta(days=2)
    async with get_sessionmaker()() as db:
        assert await service.expire_abandoned(db, later) >= 1  # other tests' leftovers too
        rec = await db.get(Recording, uuid.UUID(rid))
        assert rec.status == "failed" and rec.error == "the upload never finished"
        assert await service.purge_old_audio(db) >= 1
        assert (await db.get(Recording, uuid.UUID(rid), populate_existing=True)).audio_deleted_at
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))


def test_working_days_skip_weekends_in_the_persons_timezone():
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    friday = datetime(2026, 12, 11, 10, 0, tzinfo=ist)
    saturday = datetime(2026, 12, 12, 10, 0, tzinfo=ist)
    monday = datetime(2026, 12, 14, 10, 0, tzinfo=ist)
    assert service.add_working_days(friday, 3, ist) == datetime(2026, 12, 16, 10, 0, tzinfo=ist)
    assert service.add_working_days(saturday, 3, ist) == datetime(2026, 12, 16, 10, 0, tzinfo=ist)
    assert service.add_working_days(monday, 3, ist) == datetime(2026, 12, 17, 10, 0, tzinfo=ist)
    # Friday 23:00 in India is still Friday there, though it is Friday 17:30 UTC.
    late = datetime(2026, 12, 11, 23, 0, tzinfo=ist)
    assert service.add_working_days(late, 1, ist) == datetime(2026, 12, 14, 23, 0, tzinfo=ist)


async def test_audio_is_deleted_three_working_days_after_the_meeting(
    client, login, queued, tmp_path
):
    """Ended Friday 10:00 UTC: kept through Tuesday, gone from Wednesday 10:00 (weekend skipped)."""
    friday = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=friday - timedelta(hours=1))
    await _complete(client, token, rid)
    await _transcribe(rid)
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        rec.ended_at = friday
        await db.commit()
        await service.purge_old_audio(db, datetime(2026, 12, 16, 9, 59, tzinfo=timezone.utc))
        rec = await db.get(Recording, uuid.UUID(rid), populate_existing=True)
        assert rec.audio_deleted_at is None
        await service.purge_old_audio(db, datetime(2026, 12, 16, 10, 1, tzinfo=timezone.utc))
        rec = await db.get(Recording, uuid.UUID(rid), populate_existing=True)
        assert rec.audio_deleted_at is not None and rec.transcript_item_id is not None
    assert not list((tmp_path / "data" / "recordings").rglob("00000*"))


async def test_audio_still_being_transcribed_waits_for_the_backstop(client, login, queued):
    friday = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    _d, _k, token, _ = await _pair(client, login)
    rid = await _record(client, token, started_at=friday)
    await _complete(client, token, rid)
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        rec.status, rec.ended_at = "transcribing", friday
        await db.commit()
        # Past the 3 working days, but still in use: kept.
        await service.purge_old_audio(db, datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc))
        rec = await db.get(Recording, uuid.UUID(rid), populate_existing=True)
        assert rec.audio_deleted_at is None
        # Seven calendar days after it started: deleted whatever its state.
        await service.purge_old_audio(db, datetime(2026, 12, 18, 10, 1, tzinfo=timezone.utc))
        assert (await db.get(Recording, uuid.UUID(rid), populate_existing=True)).audio_deleted_at
