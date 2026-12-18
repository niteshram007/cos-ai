"""Detailed meeting notes (2026-12-18): the summary keeps notes by topic and its own cost, which
shows in the person's AI spend; uploads get an accurate second transcription, piece by piece,
that replaces the quick one."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import numpy as np
import pytest
from anthropic.types.beta import BetaTextBlock
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.models import AuditLog, Meeting, Recording, RecordingWindow, SourceItem
from app.db.session import get_sessionmaker
from app.intelligence.meetings import generate_digest
from app.recordings import service
from app.recordings.stt import Segment
from tests.test_meeting_reports import DIGEST, _series
from tests.test_recordings import RATE, ItemsChanged, queued, storage  # noqa: F401

NOTES = [
    {
        "topic": "Q1 plan",
        "start": "00:00",
        "points": ["The CEO opened the Q1 plan review.", "Budget stays at 1.2 crore (unclear)."],
    },
    {"topic": "Hiring", "start": "12:30", "points": ["Ravi Kumar raised hiring."]},
]


class UsageLLM:
    """A model reply with usage, as the real API reports it."""

    def __init__(self, reply: dict) -> None:
        self.reply = reply
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(
            content=[BetaTextBlock(type="text", text=json.dumps(self.reply))],
            stop_reason="end_turn",
            model="claude-opus-5-5",
            usage={"input_tokens": 10_000, "output_tokens": 4_000},
        )


async def test_digest_has_detailed_notes_and_its_cost_shows_in_ai_spend(
    client, login, db, principal
):
    _event, meeting = await _series(db, principal, series=f"s-{uuid.uuid4()}")
    llm = UsageLLM({**DIGEST, "notes": NOTES})
    await generate_digest(db, llm, principal, meeting)
    await db.commit()
    call = llm.calls[0]
    assert "Accuracy comes first" in call["system"][0]["text"]
    assert call["output_config"]["effort"] == get_settings().digest_effort == "high"
    assert call["max_tokens"] == 20_000
    await db.refresh(meeting)
    assert [n["topic"] for n in meeting.digest["notes"]] == ["Q1 plan", "Hiring"]
    assert meeting.digest["notes"][0]["points"][1].endswith("(unclear).")
    assert meeting.digest["model"] == "claude-opus-5-5"
    assert meeting.digest["usage"]["output_tokens"] == 4_000

    u = (await client.get("/api/v1/agent/usage")).json()
    # 10k in at $4/M + 4k out at $20/M = $0.12
    assert u["month_parts"]["meetings"] == pytest.approx(0.12)
    assert u["month"]["cost_usd"] >= 0.12 and u["today"]["cost_usd"] >= 0.12
    assert u["month"]["output_tokens"] >= 4_000
    # Meeting notes don't count toward the allowance.
    assert u["allowance"]["spent_usd"] < 0.12


async def _upload(client, login, monkeypatch, seconds: float) -> str:
    mono = np.zeros(int(seconds * RATE), dtype=np.float32)
    monkeypatch.setattr(service, "decode_upload", lambda src, max_seconds: (mono, False))
    monkeypatch.setattr(service, "compact_audio", lambda samples: None)
    r = await client.post(
        "/api/v1/recordings/upload",
        files={"file": ("call.mp4", b"\0" * 1000, "video/mp4")},
        data={"title": "Call with Asha"},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _item(rid: str) -> SourceItem:
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        return await db.get(SourceItem, rec.transcript_item_id)


class WordsEngine:
    """Says which model heard it, so the two passes differ."""

    def __init__(self, model: str) -> None:
        self.model = model

    def transcribe(self, samples, sample_rate):
        return [Segment(0.0, 1.0, f"Heard by {self.model}.")]


async def test_upload_gets_an_accurate_transcript_piece_by_piece(
    client,
    login,
    queued,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(service, "WINDOW_SECONDS", 2)  # 5 s of audio: three pieces
    asked: list[str] = []

    def engine_for(model=None):
        asked.append(model)
        return WordsEngine(model)

    monkeypatch.setattr(service, "get_engine", engine_for)
    rid = await _upload(client, login, monkeypatch, 5)
    async with get_sessionmaker()() as db:
        first = await service.transcribe(db, uuid.UUID(rid), ItemsChanged())
    assert first["refine"] is True
    quick = await _item(rid)
    assert quick.extra["stt_refine"] == "pending" and quick.extra["stt_model"] == "small"
    async with get_sessionmaker()() as db:
        assert await service.stalled_refines(db) == [uuid.UUID(rid)]

    changed = ItemsChanged()
    results = []
    for _ in range(3):
        async with get_sessionmaker()() as db:
            results.append(await service.refine(db, uuid.UUID(rid), changed))
    assert [r.get("next") for r in results[:2]] == [2 * RATE, 4 * RATE]
    assert results[2]["refined"] is True and results[2]["turns"] >= 1

    accurate = await _item(rid)
    assert accurate.id == quick.id  # the same transcript, replaced
    assert accurate.extra["stt_refine"] == "done"
    assert accurate.extra["stt_model"] == get_settings().stt_model
    assert "Heard by small" in quick.body_text and "small" not in accurate.body_text
    assert accurate.body_text.count(f"Heard by {get_settings().stt_model}") == 3
    assert asked == ["small"] + [get_settings().stt_model] * 3  # one load per piece
    assert changed.calls and accurate.id in changed.calls[0][1]  # queues a new summary
    async with get_sessionmaker()() as db:
        left = await db.scalar(
            select(func.count()).where(RecordingWindow.recording_id == uuid.UUID(rid))
        )
        assert left == 0
        assert await db.scalar(
            select(AuditLog.id).where(
                AuditLog.action == "recording.refined", AuditLog.target == rid
            )
        )
        assert await service.stalled_refines(db) == []
        again = await service.refine(db, uuid.UUID(rid), changed)
    assert again == {"skipped": "nothing to refine"}

    rec = (await client.get(f"/api/v1/recordings/{rid}")).json()
    async with get_sessionmaker()() as db:
        meeting = await db.get(Meeting, uuid.UUID(rec["meeting_id"]))
        event_id = meeting.calendar_item_id
    detail = (await client.get(f"/api/v1/meetings/{event_id}")).json()
    assert detail["transcripts"][0]["accuracy"] == "done"


async def test_a_deleted_upload_stops_the_accurate_pass(client, login, queued, monkeypatch):  # noqa: F811
    monkeypatch.setattr(service, "WINDOW_SECONDS", 2)
    rid = await _upload(client, login, monkeypatch, 5)
    async with get_sessionmaker()() as db:
        await service.transcribe(db, uuid.UUID(rid), ItemsChanged())
        assert "next" in await service.refine(db, uuid.UUID(rid), ItemsChanged())
    r = await client.delete(f"/api/v1/recordings/{rid}", headers={"x-csrf-token": login})
    assert r.status_code in (200, 204), r.text
    async with get_sessionmaker()() as db:
        out = await service.refine(db, uuid.UUID(rid), ItemsChanged())
        assert "skipped" in out
        left = await db.scalar(
            select(func.count()).where(RecordingWindow.recording_id == uuid.UUID(rid))
        )
    assert left == 0


async def test_no_second_pass_when_uploads_already_use_the_accurate_model(
    client,
    login,
    queued,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(get_settings(), "stt_upload_model", "")
    rid = await _upload(client, login, monkeypatch, 3)
    async with get_sessionmaker()() as db:
        out = await service.transcribe(db, uuid.UUID(rid), ItemsChanged())
    assert "refine" not in out
    item = await _item(rid)
    assert "stt_refine" not in item.extra and item.extra["stt_model"] == get_settings().stt_model
