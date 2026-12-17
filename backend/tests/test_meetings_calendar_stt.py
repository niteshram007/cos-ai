"""2026-12-17 product refresh: the meetings calendar (date-range listing, attendee replies,
shared meetings in range) and transcription accuracy (meeting context given to speech-to-text,
model settings)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from sqlalchemy import select

from app.connectors.base import NormalizedItem, PersonRef
from app.core.config import get_settings
from app.db.models import Notification, SourceItem
from app.ingestion.service import make_pipeline
from app.recordings import stt
from app.recordings.stt import (
    HOTWORDS_MAX_CHARS,
    PROMPT_MAX_CHARS,
    FasterWhisperEngine,
    Prompt,
    Segment,
    build_prompt,
    run_engine,
)
from tests.test_phase6_tasks_devices import _pair
from tests.test_recordings import _complete, _record, _transcribe
from tests.test_team_sharing import _as, _person

# --- the context prompt ----------------------------------------------------------------------


def test_build_prompt_from_subject_and_people():
    p = build_prompt(
        "RE: [EXT] Q1   budget review",
        ["Ravi Kumar", "meera@contoso.example", "ravi kumar", None, "Asha Rao"],
        "Nitesh Sharma",
    )
    assert p is not None
    assert p.text == "Meeting: Q1 budget review. Attendees: Nitesh Sharma, Ravi Kumar, Asha Rao."
    # Names only (an email address is never spoken), once each, the recorder first.
    assert p.hotwords == "Nitesh Sharma, Ravi Kumar, Asha Rao"


def test_build_prompt_stays_short_and_handles_nothing():
    assert build_prompt(None, [], None) is None
    assert build_prompt("", ["x@y.z"], "") is None
    only_me = build_prompt(None, [], "Nitesh")
    assert only_me == Prompt(text="Meeting. Attendees: Nitesh.", hotwords="Nitesh")
    many = build_prompt("S" * 400, [f"Person Number {i}" for i in range(50)], "Me")
    assert many is not None
    assert len(many.text) <= PROMPT_MAX_CHARS
    assert many.hotwords is not None and len(many.hotwords) <= HOTWORDS_MAX_CHARS
    assert many.text.count(",") < 12  # capped at MAX_NAMES


class OldEngine:
    """An engine written before prompts existed (two arguments)."""

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, samples, sample_rate):
        self.calls += 1
        return [Segment(0.0, 1.0, "hello")]


class PromptEngine:
    """Records the prompt of every call."""

    def __init__(self) -> None:
        self.prompts: list[Prompt | None] = []

    def transcribe(self, samples, sample_rate, prompt=None):
        self.prompts.append(prompt)
        return [
            Segment(0.0, 2.0, "Let's ship the beta on Friday."),
            Segment(2.0, 4.0, "Agreed, I'll send the release notes."),
        ]


def test_run_engine_passes_the_prompt_only_where_accepted():
    samples = np.zeros(16_000, dtype=np.float32)
    prompt = Prompt("Meeting: x.", "Ravi")
    old = OldEngine()
    assert run_engine(old, samples, 16_000, prompt)[0].text == "hello" and old.calls == 1
    new = PromptEngine()
    run_engine(new, samples, 16_000, prompt)
    run_engine(new, samples, 16_000)
    assert new.prompts == [prompt, None]


class _Model:
    def __init__(self, hotwords: bool) -> None:
        self.kwargs: dict = {}
        if hotwords:
            self.transcribe = self._with_hotwords  # type: ignore[method-assign]

    def transcribe(self, audio, language=None, beam_size=5, vad_filter=False, initial_prompt=None):
        self.kwargs = {
            "language": language,
            "beam_size": beam_size,
            "initial_prompt": initial_prompt,
        }
        return iter([type("S", (), {"start": 0.0, "end": 1.0, "text": " hi "})()]), None

    def _with_hotwords(
        self,
        audio,
        language=None,
        beam_size=5,
        vad_filter=False,
        initial_prompt=None,
        hotwords=None,
    ):
        self.kwargs = {
            "language": language,
            "beam_size": beam_size,
            "initial_prompt": initial_prompt,
            "hotwords": hotwords,
        }
        return iter([type("S", (), {"start": 0.0, "end": 1.0, "text": " hi "})()]), None


def _engine(model: _Model, beam: int = 1) -> FasterWhisperEngine:
    """A FasterWhisperEngine around a stand-in model (faster-whisper isn't installed here)."""
    import inspect

    e = FasterWhisperEngine.__new__(FasterWhisperEngine)
    e._model, e._language, e._beam_size = model, None, beam
    e._hotwords = "hotwords" in inspect.signature(model.transcribe).parameters
    return e


@pytest.mark.parametrize("hotwords", [True, False])
def test_faster_whisper_engine_gives_the_prompt_to_the_model(hotwords):
    model = _Model(hotwords)
    engine = _engine(model, beam=3)
    out = engine.transcribe(
        np.zeros(16_000, dtype=np.float32), 16_000, Prompt("Meeting: x.", "Ravi")
    )
    assert out == [Segment(0.0, 1.0, "hi")]
    assert model.kwargs["initial_prompt"] == "Meeting: x." and model.kwargs["beam_size"] == 3
    assert model.kwargs["language"] is None  # never forced: detected per recording
    assert model.kwargs.get("hotwords") == ("Ravi" if hotwords else None)
    engine.transcribe(np.zeros(16_000, dtype=np.float32), 16_000)
    assert model.kwargs["initial_prompt"] is None


def test_model_defaults_and_voice_model(monkeypatch):
    s = get_settings()
    assert type(s).model_fields["stt_model"].default == "large-v3-turbo"
    assert type(s).model_fields["stt_compute_type"].default == "int8"
    assert type(s).model_fields["stt_beam_size"].default == 1
    assert type(s).model_fields["voice_stt_model"].default == "small"
    # VOICE_STT_MODEL= (empty, as in older .env files) still means "small", not the big model.
    monkeypatch.setattr(s, "voice_stt_model", "")
    assert stt.voice_model() == "small"
    monkeypatch.setattr(s, "voice_stt_model", "base")
    assert stt.voice_model() == "base"


# --- the prompt in the transcription task ----------------------------------------------------


@pytest.fixture
def prompt_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "data"))
    e = PromptEngine()
    stt.set_engine(e)
    yield e
    stt.set_engine(None)


async def _calendar_with_people(db, principal, start, end, subject="Beta launch sync", **extra):
    pipe = make_pipeline(db, principal, None)
    ext = f"cal-{uuid.uuid4()}"
    await pipe.upsert(
        [
            NormalizedItem(
                source="calendar",
                external_id=ext,
                occurred_at=start,
                ends_at=end,
                subject=subject,
                people=[
                    PersonRef("ceo@contoso.example", "Test CEO", "organizer"),
                    PersonRef("ravi@contoso.example", "Ravi Kumar", "attendee"),
                    PersonRef("meera@contoso.example", "Meera Iyer", "attendee"),
                ],
                extra={
                    "attendee_responses": {
                        "ravi@contoso.example": "accepted",
                        "meera@contoso.example": "declined",
                    },
                    **extra,
                },
            )
        ]
    )
    await pipe.commit()
    return await db.scalar(select(SourceItem).where(SourceItem.external_id == ext))


@pytest.fixture
def queued(monkeypatch):
    async def fake_queue(rec):
        return None

    monkeypatch.setattr("app.api.v1.recordings._queue", fake_queue)


async def test_transcription_is_given_the_meeting_context(
    client, login, queued, db, principal, prompt_engine
):
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    await _calendar_with_people(
        db,
        principal,
        now - timedelta(minutes=70),
        now - timedelta(minutes=10),
        subject="RE: Beta launch sync",
    )
    rid = await _record(client, token, started_at=now - timedelta(minutes=60))
    assert (await _complete(client, token, rid)).status_code == 200
    result, _ = await _transcribe(rid)
    assert result["turns"] == 2
    [prompt] = prompt_engine.prompts
    assert prompt is not None
    assert prompt.text.startswith("Meeting: Beta launch sync. Attendees: Test CEO")
    assert "Ravi Kumar" in prompt.text and "Meera Iyer" in prompt.text
    assert "@" not in prompt.text and prompt.hotwords and "Ravi Kumar" in prompt.hotwords


async def test_private_meetings_and_unscheduled_recordings_give_no_subject(
    client, login, queued, db, principal, prompt_engine, monkeypatch
):
    _d, _k, token, _ = await _pair(client, login)
    now = datetime.now(timezone.utc)
    # An unscheduled conversation: only the recorder's name.
    rid = await _record(client, token, started_at=now - timedelta(days=3), title="hallway.m4a")
    await _complete(client, token, rid)
    await _transcribe(rid)
    assert prompt_engine.prompts[-1] == Prompt("Meeting. Attendees: Test CEO.", "Test CEO")

    # Turned off: no prompt at all.
    monkeypatch.setattr(get_settings(), "stt_context_prompt", False)
    rid = await _record(client, token, started_at=now - timedelta(days=4))
    await _complete(client, token, rid)
    await _transcribe(rid)
    assert prompt_engine.prompts[-1] is None


# --- the calendar API ------------------------------------------------------------------------


async def test_meetings_in_a_date_range_with_replies(client, login, db, principal):
    base = datetime(2031, 3, 3, 9, 0, tzinfo=timezone.utc)  # a Monday, clear of other tests
    inside = await _calendar_with_people(db, principal, base, base + timedelta(hours=1))
    await _calendar_with_people(
        db, principal, base + timedelta(days=9), base + timedelta(days=9, hours=1)
    )
    r = await client.get(
        "/api/v1/meetings",
        params={"start": base.date().isoformat() + "T00:00:00Z", "end": "2031-03-08T00:00:00Z"},
    )
    assert r.status_code == 200, r.text
    meetings = r.json()["meetings"]
    assert [m["id"] for m in meetings] == [str(inside.id)]
    m = meetings[0]
    assert m["organizer"] == {"name": "Test CEO", "email": "ceo@contoso.example"}
    by_name = {a["name"]: a for a in m["attendees"]}
    assert m["attendees"][0]["name"] == "Test CEO" and by_name["Test CEO"]["is_organizer"]
    assert by_name["Ravi Kumar"]["response"] == "accepted"
    assert by_name["Meera Iyer"]["response"] == "declined"
    assert m["is_all_day"] is False

    # Both ends or neither; at most 62 days; end after start.
    assert (
        await client.get("/api/v1/meetings", params={"start": "2031-03-03T00:00:00Z"})
    ).status_code == 422
    bad = {"start": "2031-03-03T00:00:00Z", "end": "2031-06-03T00:00:00Z"}
    assert (await client.get("/api/v1/meetings", params=bad)).status_code == 422
    bad = {"start": "2031-03-03T00:00:00Z", "end": "2031-03-02T00:00:00Z"}
    assert (await client.get("/api/v1/meetings", params=bad)).status_code == 422
    # The old form still works.
    assert (await client.get("/api/v1/meetings", params={"when": "upcoming"})).status_code == 200


async def test_shared_meetings_in_a_range_and_notification_link(
    client, login, fake_redis, db, principal
):
    ravi = await _person(db, "ravi@contoso.example", "Ravi Kumar")
    base = datetime(2031, 4, 7, 10, 0, tzinfo=timezone.utc)
    event = await _calendar_with_people(db, principal, base, base + timedelta(hours=1))
    from app.db.models import Meeting

    db.add(Meeting(principal_id=principal.id, calendar_item_id=event.id, digest={"summary": "x"}))
    await db.commit()
    owner = {"x-csrf-token": login}
    r = await client.post(
        f"/api/v1/meetings/{event.id}/shares",
        json={"emails": ["ravi@contoso.example"]},
        headers=owner,
    )
    assert r.status_code == 201, r.text
    share_id = r.json()["shares"][0]["id"]
    note = await db.scalar(
        select(Notification).where(
            Notification.principal_id == ravi.id, Notification.kind == "meeting_shared"
        )
    )
    assert note is not None and note.link == f"/app/meetings/shared/{share_id}"

    await _as(client, fake_redis, ravi)
    week = {"start": "2031-04-07T00:00:00Z", "end": "2031-04-12T00:00:00Z"}
    shared = (await client.get("/api/v1/shared", params=week)).json()["shared"]
    assert [s["id"] for s in shared] == [share_id]
    assert shared[0]["end"] == (base + timedelta(hours=1)).isoformat()
    later = {"start": "2031-04-14T00:00:00Z", "end": "2031-04-19T00:00:00Z"}
    assert (await client.get("/api/v1/shared", params=later)).json()["shared"] == []
    assert (
        await client.get("/api/v1/shared", params={"end": "2031-04-19T00:00:00Z"})
    ).status_code == 422
