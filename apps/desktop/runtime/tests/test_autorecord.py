"""Auto-record: calendar + call detection start (or offer) a recording and stop it after the call."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from cos_runtime import autorecord as A
from cos_runtime.recorder import RecorderError

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.t = NOW.timestamp()

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class Mic:
    def __init__(self) -> None:
        self.users: list[str] | None = []

    def mic_users(self) -> list[str] | None:
        return self.users


class FakeRecorder:
    def __init__(self) -> None:
        self.recording = False
        self.titles: list[str | None] = []
        self.stops = 0
        self.refuse: str | None = None
        self.rid = 0

    def status(self) -> dict[str, Any]:
        if not self.recording:
            return {"recording": False}
        return {"recording": True, "recording_id": f"r{self.rid}"}

    def start_by_hand(self) -> None:
        self.recording, self.rid = True, self.rid + 1

    async def start(self, title: str | None) -> dict[str, Any]:
        if self.refuse:
            raise RecorderError(self.refuse)
        self.start_by_hand()
        self.titles.append(title)
        return self.status()

    async def stop(self) -> dict[str, Any]:
        if not self.recording:
            raise RecorderError("not recording")
        self.recording = False
        self.stops += 1
        return self.status()


class FakeClient:
    def __init__(self) -> None:
        self.schedule: dict[str, Any] = {"mode": "ask", "adhoc": "ask", "meetings": []}
        self.status_code = 200
        self.fetches = 0

    async def _device_request(self, method: str, path: str, **_: Any):
        assert (method, path) == ("GET", "/api/v1/devices/recordings/schedule")
        self.fetches += 1
        return httpx.Response(self.status_code, json=self.schedule), None


class FakeRuntime:
    def __init__(self) -> None:
        self.paired = True
        self.client = FakeClient()
        self.recorder = FakeRecorder()


def meeting(action: str, *, start=-5, minutes=30, title="Weekly sync", external=False, id="m1"):
    s = NOW + timedelta(minutes=start)
    return {
        "id": id,
        "title": title,
        "start": s.isoformat(),
        "end": (s + timedelta(minutes=minutes)).isoformat(),
        "action": action,
        "external": external,
    }


@pytest.fixture
def env():
    rt, mic, clock, notes = FakeRuntime(), Mic(), Clock(), []
    auto = A.AutoRecorder(rt, detector=mic, clock=clock, notify=lambda t, b: notes.append(t))
    return rt, mic, clock, notes, auto


async def ticks(auto, clock, n=1, step=A.TICK_SECONDS):
    for _ in range(n):
        await auto.tick()
        clock.advance(step)


async def test_auto_mode_records_the_meeting_and_stops_after_the_call(env):
    rt, mic, clock, notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("auto")]}
    await ticks(auto, clock, 2)
    assert rt.recorder.titles == []  # no call, no recording
    mic.users = ["ms-teams"]
    await ticks(auto, clock)
    assert rt.recorder.titles == []  # seen once: could be a sound check
    await ticks(auto, clock)
    assert rt.recorder.titles == ["Weekly sync"] and notes == ["Recording “Weekly sync”"]
    assert auto.status()["in_call"] and auto.status()["mode"] == "auto"
    await ticks(auto, clock, 3)
    mic.users = []
    await ticks(auto, clock, 5)  # 25 s without the call: keep going (a dropped call)
    assert rt.recorder.recording
    await ticks(auto, clock, 2)
    assert not rt.recorder.recording and rt.recorder.stops == 1 and notes[-1] == "Recording saved"
    # Rejoining the same meeting records again.
    mic.users = ["ms-teams"]
    await ticks(auto, clock, 2)
    assert rt.recorder.titles == ["Weekly sync", "Weekly sync"]
    # The schedule was fetched once, then reused.
    assert rt.client.fetches == 1


async def test_ask_mode_shows_a_question_and_records_on_yes(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {
        "mode": "ask",
        "adhoc": "ask",
        "meetings": [meeting("ask", title="Acme pricing", external=True)],
    }
    mic.users = ["zoom.exe"]
    await ticks(auto, clock, 2)
    prompt = auto.status()["prompt"]
    assert prompt == {"key": "m1", "title": "Acme pricing", "external": True}
    assert rt.recorder.titles == []
    with pytest.raises(LookupError):
        await auto.answer("other", True)
    await auto.answer("m1", True)
    assert rt.recorder.titles == ["Acme pricing"] and auto.status()["prompt"] is None
    # Started from the question, so it also stops when the call ends.
    mic.users = []
    await ticks(auto, clock, 8)
    assert not rt.recorder.recording


async def test_no_thanks_is_remembered_for_that_meeting(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "ask", "adhoc": "ask", "meetings": [meeting("ask")]}
    mic.users = ["teams.exe"]
    await ticks(auto, clock, 2)
    await auto.answer("m1", False)
    await ticks(auto, clock, 10)
    mic.users = []
    await ticks(auto, clock, 10)
    mic.users = ["teams.exe"]
    await ticks(auto, clock, 4)
    assert auto.status()["prompt"] is None and rt.recorder.titles == []


async def test_unanswered_question_goes_away_with_the_call(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "ask", "adhoc": "ask", "meetings": [meeting("ask")]}
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    assert auto.status()["prompt"] is not None
    mic.users = []
    await ticks(auto, clock, 8)
    assert auto.status()["prompt"] is None
    with pytest.raises(LookupError):
        await auto.answer("m1", True)


async def test_a_call_off_the_calendar_is_only_asked_about(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": []}
    # A browser using the microphone outside a meeting could be anything: ignored.
    mic.users = ["firefox"]
    await ticks(auto, clock, 3)
    assert auto.status()["prompt"] is None
    # A meeting app: asked, never recorded on its own (nobody knows who is on the call).
    mic.users = ["zoom"]
    await ticks(auto, clock, 2)
    prompt = auto.status()["prompt"]
    assert prompt["title"] == "Zoom call" and rt.recorder.titles == []
    await auto.answer(prompt["key"], False)
    # The same call isn't asked about again, even after a short gap in the audio stream...
    await ticks(auto, clock, 3)
    mic.users = []
    await ticks(auto, clock, 2)
    mic.users = ["zoom"]
    await ticks(auto, clock, 4)
    assert auto.status()["prompt"] is None
    # ...but the next call is.
    mic.users = []
    await ticks(auto, clock, 7)
    mic.users = ["zoom"]
    await ticks(auto, clock, 2)
    assert auto.status()["prompt"] is not None


async def test_browser_counts_during_a_meeting(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("auto")]}
    mic.users = ["chrome"]
    await ticks(auto, clock, 2)
    assert rt.recorder.titles == ["Weekly sync"]


async def test_skip_off_early_and_after_the_meeting(env):
    rt, mic, clock, _notes, auto = env
    mic.users = ["teams"]
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("skip")]}
    await ticks(auto, clock, 3)
    assert auto.status()["prompt"] is None and rt.recorder.titles == []  # not even asked
    # Off: nothing at all, not even unscheduled calls.
    auto.reset()
    rt.client.schedule = {"mode": "off", "adhoc": "off", "meetings": []}
    await ticks(auto, clock, 3)
    assert auto.status()["prompt"] is None and rt.recorder.titles == []
    # Joining 5 minutes early counts; a meeting that is over doesn't.
    auto.reset()
    rt.client.schedule = {
        "mode": "auto",
        "adhoc": "off",
        "meetings": [meeting("auto", start=-70, minutes=30, id="old"), meeting("auto", start=8)],
    }
    await ticks(auto, clock, 2)
    assert rt.recorder.titles == ["Weekly sync"]


async def test_overlapping_meetings_take_the_most_careful_rule(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {
        "mode": "auto",
        "adhoc": "ask",
        "meetings": [
            meeting("auto", id="internal", title="Standup", start=-5),
            meeting("ask", id="client", title="Acme pricing", start=-10, external=True),
        ],
    }
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    assert auto.status()["prompt"]["key"] == "client" and rt.recorder.titles == []


async def test_a_call_keeps_its_decision_when_the_next_meeting_starts(env):
    """Declining an external call must not let the next (auto) meeting record it."""
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {
        "mode": "auto",
        "adhoc": "ask",
        "meetings": [
            meeting("ask", id="client", title="Acme pricing", start=-50, minutes=60),
            meeting("auto", id="next", title="Standup", start=12),
        ],
    }
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    await auto.answer("client", False)
    clock.advance(10 * 60)  # the standup's early window opens while the call goes on
    await ticks(auto, clock, 6)
    assert rt.recorder.titles == [] and auto.status()["prompt"] is None


async def test_a_skipped_meetings_call_stays_skipped(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {
        "mode": "auto",
        "adhoc": "ask",
        "meetings": [
            meeting("skip", id="hr", title="HR interview", start=-5, minutes=10),
            meeting("auto", id="next", title="Standup", start=12),
        ],
    }
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    clock.advance(10 * 60)
    await ticks(auto, clock, 4)
    assert rt.recorder.titles == []


async def test_a_recording_you_start_in_its_place_is_left_alone(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("auto")]}
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    assert rt.recorder.titles == ["Weekly sync"]
    rt.recorder.recording = False
    rt.recorder.start_by_hand()  # stopped from the tray and started again within one check
    await ticks(auto, clock)
    mic.users = []
    await ticks(auto, clock, 10)
    assert rt.recorder.recording and rt.recorder.stops == 0


async def test_off_mode_does_not_watch_the_microphone(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "off", "adhoc": "off", "meetings": []}
    calls = []
    mic.mic_users = lambda: calls.append(1) or ["teams"]  # type: ignore[method-assign]
    await ticks(auto, clock, 3)
    assert calls == [] and auto.status()["in_call"] is False


def test_windows_in_use_entries():
    now = NOW.timestamp()
    started = int((now - 60 + A.FILETIME_EPOCH) * 10_000_000)
    assert A.filetime_in_use(started, 0, now, 3600)
    assert not A.filetime_in_use(started, started + 1, now, 3600)  # stopped
    assert not A.filetime_in_use(0, 0, now, 3600)  # never used
    old = int((now - 9 * 3600 + A.FILETIME_EPOCH) * 10_000_000)
    assert not A.filetime_in_use(old, 0, now, 8 * 3600)  # a crashed app's leftover


async def test_your_own_recordings_are_left_alone(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("auto")]}
    rt.recorder.recording = True  # you started one from the tray
    mic.users = ["teams"]
    await ticks(auto, clock, 3)
    mic.users = []
    await ticks(auto, clock, 10)
    assert rt.recorder.recording and rt.recorder.titles == [] and rt.recorder.stops == 0


async def test_stopping_an_auto_recording_yourself_is_respected(env):
    rt, mic, clock, _notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("auto")]}
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    assert rt.recorder.recording
    rt.recorder.recording = False  # stopped from the tray, call still on
    await ticks(auto, clock, 5)
    assert rt.recorder.titles == ["Weekly sync"]


async def test_overrun_is_mentioned_once(env):
    rt, mic, clock, notes, auto = env
    rt.client.schedule = {
        "mode": "auto",
        "adhoc": "ask",
        "meetings": [meeting("auto", start=-5, minutes=10)],
    }
    mic.users = ["teams"]
    await ticks(auto, clock, 2)
    clock.advance(16 * 60)
    await ticks(auto, clock, 3)
    assert notes.count("Still recording “Weekly sync”") == 1 and rt.recorder.recording


async def test_refused_start_is_reported_and_retried_later(env):
    rt, mic, clock, notes, auto = env
    rt.client.schedule = {"mode": "auto", "adhoc": "ask", "meetings": [meeting("auto")]}
    rt.recorder.refuse = "audio capture is not available here"
    mic.users = ["teams"]
    await ticks(auto, clock, 5)
    assert notes == ["Couldn't record this meeting"]
    rt.recorder.refuse = None
    clock.advance(5 * 60)
    await ticks(auto, clock)
    assert rt.recorder.titles == ["Weekly sync"]


async def test_server_off_and_signed_out(env):
    rt, mic, clock, _notes, auto = env
    rt.client.status_code = 409  # recordings turned off on the server
    mic.users = ["teams"]
    await ticks(auto, clock, 3)
    assert auto.status()["mode"] == "off" and auto.status()["prompt"] is None
    rt.paired = False
    await ticks(auto, clock)
    assert auto.status() == {"mode": "off", "available": False, "in_call": False, "prompt": None}


def test_pactl_parsing_skips_ourselves_and_paused_streams():
    raw = json.dumps(
        [
            {
                "corked": False,
                "properties": {
                    "application.process.binary": "Teams",
                    "application.process.id": "10",
                },
            },
            {
                "corked": False,
                "properties": {
                    "application.process.binary": "cos-runtime",
                    "application.process.id": "99",
                },
            },
            {
                "corked": False,
                "properties": {"application.name": "Firefox", "application.process.id": "11"},
            },
            {
                "corked": True,
                "properties": {
                    "application.process.binary": "zoom",
                    "application.process.id": "12",
                },
            },
            {
                "corked": False,
                "properties": {
                    "application.process.binary": "python3",
                    "application.process.id": "42",
                },
            },
        ]
    )
    d = A.PulseDetector(own_pid=42)
    d._run = lambda *args: raw if args[1:2] == ("-f",) else None  # type: ignore[method-assign]
    assert d.mic_users() == ["teams", "firefox"]

    text = (
        "Source Output #7\n\tDriver: protocol-native.c\n\tCorked: no\n\tProperties:\n"
        '\t\tapplication.name = "ZOOM VoiceEngine"\n\t\tapplication.process.binary = "zoom"\n'
        '\t\tapplication.process.id = "77"\n'
        'Source Output #8\n\tCorked: yes\n\tProperties:\n\t\tapplication.process.binary = "skype"\n'
    )
    d._run = lambda *args: text if args == ("pactl", "list", "source-outputs") else None  # type: ignore[method-assign]
    assert d.mic_users() == ["zoom"]
    # No pactl at all (PipeWire without pulseaudio-utils): pw-dump instead.
    dump = json.dumps(
        [
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "running",
                    "props": {
                        "media.class": "Stream/Input/Audio",
                        "application.process.binary": "teams-for-linux",
                        "application.process.id": "50",
                    },
                },
            },
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "idle",
                    "props": {"media.class": "Stream/Input/Audio", "application.name": "Firefox"},
                },
            },
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "running",
                    "props": {
                        "media.class": "Stream/Input/Audio",
                        "application.name": "OBS",
                        "stream.capture.sink": True,
                    },
                },
            },
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "running",
                    "props": {
                        "media.class": "Stream/Input/Audio",
                        "application.name": "cos-runtime",
                        "application.process.id": "42",
                    },
                },
            },
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "running",
                    "props": {"media.class": "Audio/Source", "node.name": "alsa_input.mic"},
                },
            },
            {"type": "PipeWire:Interface:Client", "info": {"props": {}}},
        ]
    )
    d._run = lambda *args: dump if args == ("pw-dump",) else None  # type: ignore[method-assign]
    assert d.mic_users() == ["teams-for-linux"]
    d._run = lambda *args: None  # type: ignore[method-assign]
    assert d.mic_users() is None  # no tool at all: unknown, not "no call"


def test_classify():
    assert A.classify(["msteams_8wekyb3d8bbwe", "chrome.exe"]) == (
        "msteams_8wekyb3d8bbwe",
        "chrome.exe",
    )
    assert A.classify(["obs", "firefox"]) == (None, "firefox")
    assert A.classify([]) == (None, None)
