"""Auto-record: start recording when a meeting starts, and stop when the call ends.

Two signals together:
- the calendar: the server's `GET /api/v1/devices/recordings/schedule` lists the meetings of the
  next few hours and, for each, "auto" (record), "ask" (ask first) or "skip", following the
  person's choice in Settings → Meetings and the organisation's policy;
- the call: a meeting app (Teams, Zoom, Webex, ...) is using the microphone. A browser using the
  microphone only counts during a calendar meeting (it might be anything else otherwise).

A meeting is only recorded once the call has really started, so a meeting you skip or that was
cancelled leaves no empty recording. A call that isn't on the calendar is only ever asked about.
When meetings overlap, the most careful rule wins (skip, then ask, then auto), and a call keeps
the decision made when it started until it ends, so a later meeting can't change it.
Recordings this module started stop 30 seconds after the call app releases the microphone; one
you started yourself is left alone. Declining (or stopping a recording) is remembered for that
meeting, so it isn't offered again.

Microphone use is read from the operating system: PulseAudio/PipeWire source outputs on Linux,
the privacy "microphone in use" registry entries on Windows, Core Audio's per-process input
state on macOS 14+ (through the bundled helper, see macaudio.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from cos_runtime.runtime import Runtime

log = logging.getLogger(__name__)

TICK_SECONDS = 5.0
START_AFTER_TICKS = 2  # the call must be seen twice in a row (a sound check isn't a meeting)
STOP_AFTER_SECONDS = 30.0  # the call app released the microphone this long ago
PROMPT_SECONDS = 180.0  # an unanswered question goes away
EARLY_SECONDS = 10 * 60  # joining a meeting up to 10 minutes early counts
OVERRUN_SECONDS = 10 * 60  # say so once when a recording runs this far past the meeting's end
RETRY_SECONDS = 60.0
RETRY_FAILED_SECONDS = 5 * 60  # a recording that couldn't start is tried again
FORGET_SECONDS = 24 * 3600

# Matched against the lower-case program name (Windows, Linux) or bundle id (macOS) using the
# microphone.
MEETING_APPS = (
    "teams",
    "zoom",
    "webex",
    "slack",
    "skype",
    "gotomeeting",
    "ringcentral",
    "bluejeans",
    "chime",
    "cisco",  # Webex on macOS: Cisco-Systems.Spark
)
BROWSERS = (
    "chrome",
    "chromium",
    "msedge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "safari",
    "edgemac",  # Edge on macOS: com.microsoft.edgemac
    "thebrowser",  # Arc: company.thebrowser.browser
)
OWN = "cos-runtime"


class MicDetector(Protocol):
    def mic_users(self) -> list[str] | None:
        """Lower-case names of the programs using a microphone now; None if unknown."""
        ...


class PulseDetector:
    """Linux: `pactl list source-outputs` (PulseAudio, or PipeWire's pulse server), or
    PipeWire's own `pw-dump` where pactl isn't installed (pulseaudio-utils is optional on
    PipeWire desktops such as current Ubuntu, Fedora and Kali)."""

    def __init__(self, own_pid: int | None = None) -> None:
        self.own_pid = str(own_pid if own_pid is not None else os.getpid())

    def _run(self, program: str, *args: str) -> str | None:
        env = dict(os.environ, LC_ALL="C")  # the text output is translated otherwise
        # The packaged runtime (PyInstaller) points LD_LIBRARY_PATH at its own libraries, which
        # can break system programs: give pactl the original value back.
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is not None:
            env["LD_LIBRARY_PATH"] = original
        elif getattr(sys, "frozen", False):
            env.pop("LD_LIBRARY_PATH", None)
        try:
            out = subprocess.run(  # noqa: S603 - fixed arguments, no shell
                [program, *args],  # noqa: S607 - audio tools from PATH, like the audio stack
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout if out.returncode == 0 else None

    def mic_users(self) -> list[str] | None:
        raw = self._run("pactl", "-f", "json", "list", "source-outputs")
        streams = parse_pactl_json(raw) if raw is not None else None
        if streams is None:  # older pactl without JSON output
            raw = self._run("pactl", "list", "source-outputs")
            streams = parse_pactl_text(raw) if raw is not None else None
        if streams is None:  # no pactl: ask PipeWire directly
            raw = self._run("pw-dump")
            streams = parse_pw_dump(raw) if raw is not None else None
        if streams is None:
            return None
        users = []
        for props, corked in streams:
            if corked or props.get("application.process.id") == self.own_pid:
                continue
            name = (
                props.get("application.process.binary") or props.get("application.name") or ""
            ).lower()
            if name and OWN not in name:
                users.append(name)
        return users


def parse_pactl_json(raw: str) -> list[tuple[dict[str, str], bool]] | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    out = []
    for item in data:
        if isinstance(item, dict):
            props = item.get("properties") or {}
            out.append(({str(k): str(v) for k, v in props.items()}, bool(item.get("corked"))))
    return out


def parse_pw_dump(raw: str) -> list[tuple[dict[str, str], bool]] | None:
    """Capture streams in `pw-dump` output. A stream that isn't "running" is paused (like a
    corked pulse stream); one recording a speaker's sound (stream.capture.sink) isn't a mic."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    out = []
    for obj in data:
        if not isinstance(obj, dict) or not str(obj.get("type", "")).endswith("Node"):
            continue
        info = obj.get("info") or {}
        props = info.get("props") or {}
        if not isinstance(props, dict) or props.get("media.class") != "Stream/Input/Audio":
            continue
        if str(props.get("stream.capture.sink", "")).lower() == "true":
            continue
        clean = {str(k): str(v) for k, v in props.items() if v is not None}
        out.append((clean, info.get("state") != "running"))
    return out


def parse_pactl_text(raw: str) -> list[tuple[dict[str, str], bool]]:
    out: list[tuple[dict[str, str], bool]] = []
    for block in raw.split("Source Output #")[1:]:
        props: dict[str, str] = {}
        corked = False
        for line in block.splitlines():
            line = line.strip()
            if line.lower().startswith("corked:"):
                corked = line.split(":", 1)[1].strip().lower() == "yes"
            elif " = " in line:
                key, value = line.split(" = ", 1)
                props[key.strip()] = value.strip().strip('"')
        out.append((props, corked))
    return out


class WindowsDetector:
    """Windows: the privacy settings' "currently using your microphone" list. An app is using
    the microphone while its LastUsedTimeStop is 0."""

    KEY = (
        r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
        r"\ConsentStore\microphone"
    )

    # An app that crashed while using the microphone never records a stop time; after this long
    # an "in use" entry is taken to be such a leftover, not a call.
    STALE_SECONDS = 8 * 3600

    def __init__(self, own_exe: str | None = None, clock: Any = time.time) -> None:
        self.own_exe = os.path.basename(own_exe or sys.executable).lower()
        self.clock = clock

    def mic_users(self) -> list[str] | None:
        try:
            import winreg
        except ImportError:
            return None
        users: list[str] = []

        def in_use(key: Any) -> bool:
            try:
                start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
                stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
            except OSError:
                return False
            return filetime_in_use(start, stop, self.clock(), self.STALE_SECONDS)

        def children(key: Any) -> list[str]:
            names, i = [], 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, i))
                except OSError:
                    return names
                i += 1

        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY)
        except OSError:
            return None

        def opened(parent: Any, name: str) -> Any:
            try:
                return winreg.OpenKey(parent, name)
            except OSError:  # removed since it was listed
                return None

        with root:
            for name in children(root):
                sub = opened(root, name)
                if sub is None:
                    continue
                with sub:
                    if name == "NonPackaged":
                        for path in children(sub):  # C:#Program Files#Zoom#bin#Zoom.exe
                            app = opened(sub, path)
                            if app is None:
                                continue
                            with app:
                                if in_use(app):
                                    users.append(path.rsplit("#", 1)[-1].lower())
                    elif in_use(sub):  # packaged apps: MSTeams_8wekyb3d8bbwe
                        users.append(name.lower())
        return [u for u in users if u != self.own_exe and OWN not in u]


FILETIME_EPOCH = 11_644_473_600  # seconds from 1601-01-01 (Windows) to 1970-01-01


def filetime_in_use(start: int, stop: int, now: float, stale_seconds: float) -> bool:
    """Started, not stopped, and not so long ago that it must be a crashed app's leftover."""
    if not start or stop != 0:
        return False
    started = start / 10_000_000 - FILETIME_EPOCH
    return now - started < stale_seconds


class Unsupported:
    def mic_users(self) -> list[str] | None:
        return None


def default_detector() -> MicDetector:
    if sys.platform.startswith("linux"):
        return PulseDetector()
    if sys.platform == "win32":
        return WindowsDetector()
    if sys.platform == "darwin":
        from cos_runtime.macaudio import MacDetector, helper_path

        helper = helper_path()
        if helper is not None:
            return MacDetector(helper)  # macOS 14+; on 13 it reports "can't tell"
    return Unsupported()


def classify(users: list[str]) -> tuple[str | None, str | None]:
    """(meeting app, browser) found among the programs using the microphone."""
    app = next((u for u in users if any(m in u for m in MEETING_APPS)), None)
    browser = next((u for u in users if any(b in u for b in BROWSERS)), None)
    return app, browser


def _ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


class AutoRecorder:
    def __init__(
        self,
        runtime: Runtime,
        detector: MicDetector | None = None,
        clock: Any = time.time,
        notify: Any = None,
    ) -> None:
        from cos_runtime.client import announce

        self.runtime = runtime
        self.detector = detector if detector is not None else default_detector()
        self.clock = clock
        self.notify = notify or (
            lambda title, body: announce({"title": title, "body": body, "kind": "recording"})
        )
        self.schedule: dict[str, Any] | None = None
        self._next_fetch = 0.0
        self.available: bool | None = None  # can this computer tell when a call is on?
        self.in_call = False
        # The call going on now: {"app", "since", "last_seen", "ticks", "key"}. It lasts until the
        # call app has released the microphone for STOP_AFTER_SECONDS, so a short gap is still
        # the same call. "key" is what was decided for it (a meeting id, "adhoc:...", "skip",
        # "manual"); once set, nothing else is decided until the call ends.
        self._call: dict[str, Any] | None = None
        self.prompt: dict[str, Any] | None = None
        self._handled: dict[str, tuple[str, float]] = {}
        # The recording this module started: {"key", "rid", "title", "end"}.
        self._owned: dict[str, Any] | None = None
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    # --- state -----------------------------------------------------------------------
    @property
    def mode(self) -> str:
        return str((self.schedule or {}).get("mode") or "off")

    def status(self) -> dict[str, Any]:
        p = self.prompt
        return {
            "mode": self.mode,
            "available": bool(self.available),
            "in_call": self.in_call,
            "prompt": (
                {"key": p["key"], "title": p["title"], "external": p["external"]} if p else None
            ),
        }

    def _mark(self, key: str, state: str) -> None:
        self._handled[key] = (state, self.clock())

    def _state(self, key: str) -> str | None:
        entry = self._handled.get(key)
        return entry[0] if entry else None

    def reset(self) -> None:
        """Signed out: forget the schedule and every decision."""
        self.schedule = None
        self._next_fetch = 0.0
        self.prompt = None
        self._owned = None
        self._handled.clear()
        self._call = None
        self.in_call = False
        self.available = None

    # --- loop ------------------------------------------------------------------------
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="cos-autorecord")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("auto-record check failed", exc_info=True)
            await asyncio.sleep(TICK_SECONDS)

    async def _refresh(self, now: float) -> None:
        if now < self._next_fetch:
            return
        from cos_runtime.client import Revoked

        try:
            r, _ = await self.runtime.client._device_request(
                "GET", "/api/v1/devices/recordings/schedule"
            )
        except Revoked:
            self.reset()
            self._next_fetch = now + RETRY_SECONDS
            return
        except Exception as exc:
            log.info("could not fetch the meeting schedule: %s", exc)
            self._next_fetch = now + RETRY_SECONDS  # keep the last one meanwhile
            return
        if r.status_code == 200:
            body = r.json()
            self.schedule = body
            self._next_fetch = now + float(body.get("refresh_seconds") or 300)
        elif r.status_code in (404, 409):  # older server, or recordings turned off
            self.schedule = None
            self._next_fetch = now + 15 * 60
        else:
            self._next_fetch = now + RETRY_SECONDS

    def _meetings_now(self, now: float) -> list[dict[str, Any]]:
        """Calendar meetings under way, or starting within EARLY_SECONDS."""
        out = []
        for m in (self.schedule or {}).get("meetings") or []:
            try:
                start, end = _ts(m["start"]), _ts(m["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if start - EARLY_SECONDS <= now < end:
                out.append({**m, "_start": start, "_end": end})
        return out

    @staticmethod
    def _most_careful(meetings: list[dict[str, Any]]) -> dict[str, Any]:
        """Overlapping meetings: skip beats ask beats auto; then the latest start."""
        rank = {"skip": 0, "ask": 1, "auto": 2}
        return min(meetings, key=lambda m: (rank.get(m.get("action"), 1), -m["_start"]))

    async def tick(self) -> None:
        now = self.clock()
        if self.runtime.paired:
            await self._refresh(now)  # outside the lock: an answer never waits for the network
        async with self._lock:
            await self._tick(self.clock())

    def _track_call(self, call: str | None, now: float) -> None:
        c = self._call
        if call is not None:
            if c is None:
                self._call = {"app": call, "since": now, "last_seen": now, "ticks": 1, "key": None}
            else:
                c["last_seen"] = now
                c["ticks"] += 1
        elif c is not None and now - c["last_seen"] >= STOP_AFTER_SECONDS:
            self._call = None

    async def _tick(self, now: float) -> None:
        for key in [k for k, (_s, t) in self._handled.items() if now - t > FORGET_SECONDS]:
            self._handled.pop(key, None)
        if not self.runtime.paired:
            self.reset()
            return
        if self.mode == "off" and self._owned is None and self.prompt is None:
            self._call, self.in_call = None, False  # nothing to watch for: don't poll the OS
            return
        users = await asyncio.to_thread(self.detector.mic_users)
        self.available = users is not None
        meetings = self._meetings_now(now)
        app, browser = classify(users or [])
        detected = app or (browser if meetings else None)
        self.in_call = detected is not None
        self._track_call(detected, now)
        call = self._call
        rec = self.runtime.recorder.status()
        recording = bool(rec.get("recording"))

        # 1. A recording we started: stop it when the call is over.
        if self._owned is not None:
            owned = self._owned
            if not recording or rec.get("recording_id") != owned["rid"]:
                # Stopped from the tray, discarded, the capture ended, or replaced by yours.
                if self._state(owned["key"]) == "recording":
                    self._mark(owned["key"], "stopped")
                self._owned = None
                if recording and call is not None:
                    call["key"] = "manual"
                return
            if call is None:
                await self._stop_owned()
                return
            end = owned.get("end")
            if end is not None and now > end + OVERRUN_SECONDS and not owned.get("overrun"):
                owned["overrun"] = True
                self.notify(
                    f"Still recording “{owned['title']}”",
                    "The meeting was due to end 10 minutes ago. Stop the recording from the "
                    "tray menu if it's over.",
                )
            return

        # 2. A question on screen: it goes away when the call does, or after a while.
        if self.prompt is not None:
            p = self.prompt
            if recording or now >= p["expires"] or call is None:
                self._mark(p["key"], "ignored")
                self.prompt = None
            return

        if call is None:
            return
        if recording:  # you are recording this call yourself
            call["key"] = call["key"] or "manual"
            return
        if self.mode == "off" or call["ticks"] < START_AFTER_TICKS:
            return
        if call["key"] is not None and not self._retry_due(call["key"], now):
            return  # this call was already decided

        # 3. A call has started: record, ask, or leave it.
        if call["key"] is not None:
            key = call["key"]  # retrying a recording that couldn't start
            target = call["target"]
        elif meetings:
            m = self._most_careful(meetings)
            target = {
                "key": m["id"],
                "title": str(m.get("title") or "Meeting"),
                "action": m.get("action"),
                "external": bool(m.get("external")),
                "end": m["_end"],
            }
        else:
            target = {
                "key": f"adhoc:{call['app']}:{int(call['since'])}",
                "title": _call_title(call["app"]),
                "action": (self.schedule or {}).get("adhoc", "off"),
                "external": True,
                "end": None,
            }
        key = target["key"]
        call["key"], call["target"] = key, target
        if target["action"] not in ("auto", "ask"):
            return  # skip (or off) for the whole call
        if self._state(key) not in (None, "ended", "failed"):
            return  # declined, ignored or stopped by you: not offered again
        if self._state(key) == "failed" and not self._retry_due(key, now):
            return
        if target["action"] == "auto":
            await self._start(key, target["title"], target["end"], automatic=True)
        else:
            self.prompt = {
                "key": key,
                "title": target["title"],
                "external": target["external"],
                "end": target["end"],
                "expires": now + PROMPT_SECONDS,
            }
            self._mark(key, "asked")

    def _retry_due(self, key: str, now: float) -> bool:
        entry = self._handled.get(key)
        return entry is not None and entry[0] == "failed" and now - entry[1] >= RETRY_FAILED_SECONDS

    async def _start(self, key: str, title: str, end: float | None, *, automatic: bool) -> bool:
        from cos_runtime.recorder import RecorderError

        try:
            started = await self.runtime.recorder.start(title)
        except RecorderError as exc:
            self._mark(key, "failed")
            self.notify("Couldn't record this meeting", str(exc)[:200])
            return False
        except Exception:
            log.warning("auto-record could not start", exc_info=True)
            self._mark(key, "failed")
            self.notify("Couldn't record this meeting", "The COS AI server didn't respond.")
            return False
        rid = (started or {}).get("recording_id")
        self._owned = {"key": key, "rid": rid, "title": title, "end": end}
        self._mark(key, "recording")
        if automatic:
            self.notify(
                f"Recording “{title}”",
                "Started automatically. Let everyone on the call know. Stop or discard it from "
                "the tray menu.",
            )
        return True

    async def _stop_owned(self) -> None:
        from cos_runtime.recorder import RecorderError

        owned, self._owned = self._owned, None
        assert owned is not None
        # The meeting may still go on (dropped call, rejoin): offer it again then.
        self._mark(owned["key"], "ended")
        try:
            await self.runtime.recorder.stop()
        except RecorderError:
            return
        self.notify(
            "Recording saved",
            f"The call ended, so “{owned['title']}” stopped recording. The transcript and notes "
            "appear under Meetings in a few minutes.",
        )

    async def answer(self, key: str, accept: bool) -> dict[str, Any]:
        """The person answered the question: record it, or not now."""
        async with self._lock:
            p = self.prompt
            if p is None or p["key"] != key:
                raise LookupError("that question is no longer open")
            self.prompt = None
            if not accept:
                self._mark(key, "declined")
                return self.status()
            if not await self._start(key, p["title"], p["end"], automatic=False):
                raise RuntimeError("the recording could not start")
            return self.status()


def _call_title(app: str) -> str:
    for name, label in (
        ("teams", "Teams call"),
        ("zoom", "Zoom call"),
        ("webex", "Webex call"),
        ("slack", "Slack huddle"),
    ):
        if name in app:
            return label
    return "Call"
