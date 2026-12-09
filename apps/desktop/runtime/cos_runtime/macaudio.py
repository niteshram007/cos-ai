"""macOS audio through the bundled helper `cos-audio-mac` (apps/desktop/mac-audio/main.swift).

Python can't use ScreenCaptureKit, so a small Swift program does the capture and streams the
recorder's own format on its stdout: interleaved s16le, 16 kHz, 2 channels (0 = microphone,
1 = the Mac's sound). Status lines come on stderr: "READY", or "ERROR <kind> <message>".
Closing its stdin stops it.

The same helper answers `mic-users` (which apps are using a microphone, macOS 14+) for
auto-record's call detection.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

HELPER_NAME = "cos-audio-mac"
START_TIMEOUT = 60.0  # the first run waits for the person to answer the microphone prompt
OWN_BUNDLE = "ai.chiefofstaff.desktop"

# Friendly versions of the helper's "ERROR <kind>" lines.
MESSAGES = {
    "microphone": (
        "macOS doesn't let Chief of Staff use the microphone. Turn it on in System Settings > "
        "Privacy & Security > Microphone, then try again."
    ),
    "screen-recording": (
        "macOS doesn't let Chief of Staff record the computer's sound yet. Turn on Chief of "
        "Staff in System Settings > Privacy & Security > Screen & System Audio Recording, then "
        "quit and reopen the app."
    ),
    "unsupported": "Recording meetings needs macOS 13 (Ventura) or newer.",
}

# Helper processes recording right now (their own microphone use isn't a call).
_active_pids: set[int] = set()


def helper_path() -> Path | None:
    """The bundled helper: next to the runtime executable in Contents/MacOS. The environment
    variable COS_MAC_AUDIO_HELPER overrides it (development, tests)."""
    override = os.environ.get("COS_MAC_AUDIO_HELPER")
    candidates = [Path(override)] if override else []
    candidates.append(Path(sys.executable).resolve().parent / HELPER_NAME)
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def _error(line: str) -> str:
    kind, _, message = line.removeprefix("ERROR ").partition(" ")
    return MESSAGES.get(kind) or f"macOS audio capture failed: {message or kind}"


class MacHelperSource:
    """An AudioSource (see recorder.py) backed by `cos-audio-mac record`."""

    def __init__(self, helper: Path, start_timeout: float = START_TIMEOUT) -> None:
        self.helper = helper
        self.start_timeout = start_timeout
        self._proc: subprocess.Popen[bytes] | None = None
        self._status: queue.Queue[str] = queue.Queue()
        self.last_error: str | None = None

    def _read_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("ERROR "):
                self.last_error = _error(line)
            if line == "READY" or line.startswith("ERROR "):
                self._status.put(line)
        self._status.put("EXIT")

    def start(self) -> None:
        from cos_runtime.recorder import RecorderError

        try:
            proc = subprocess.Popen(  # noqa: S603 - our own bundled helper, fixed arguments
                [str(self.helper), "record"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:  # e.g. macOS 12: the helper needs 13
            raise RecorderError(f"{MESSAGES['unsupported']} ({exc})") from exc
        self._proc = proc
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
        try:
            status = self._status.get(timeout=self.start_timeout)
        except queue.Empty:
            status = "TIMEOUT"
        if status != "READY":
            self.stop()
            if status == "TIMEOUT":
                raise RecorderError("macOS audio capture didn't start in time")
            raise RecorderError(self.last_error or "macOS audio capture stopped unexpectedly")
        _active_pids.add(proc.pid)

    def read(self, frames: int) -> bytes:
        from cos_runtime.recorder import FRAME_BYTES, RecorderError

        proc = self._proc
        if proc is None or proc.stdout is None:
            raise RecorderError("macOS audio capture isn't running")
        want = frames * FRAME_BYTES
        out = bytearray()
        while len(out) < want:
            chunk = proc.stdout.read(want - len(out))
            if not chunk:
                raise RecorderError(self.last_error or "macOS audio capture stopped unexpectedly")
            out += chunk
        return bytes(out)

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        _active_pids.discard(proc.pid)
        try:
            if proc.stdin is not None:
                proc.stdin.close()  # the helper stops when its stdin closes
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


class MacDetector:
    """Auto-record's call detection on macOS: `cos-audio-mac mic-users` (macOS 14+)."""

    def __init__(self, helper: Path) -> None:
        self.helper = helper

    def mic_users(self) -> list[str] | None:
        try:
            out = subprocess.run(  # noqa: S603 - our own bundled helper, fixed arguments
                [str(self.helper), "mic-users"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode != 0:
            return None
        return parse_mic_users(out.stdout, _active_pids)


def parse_mic_users(raw: str, exclude_pids: set[int]) -> list[str] | None:
    try:
        data: Any = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("supported"):
        return None  # macOS 13: can't tell
    users = []
    for app in data.get("apps") or []:
        if not isinstance(app, dict):
            continue
        bundle = str(app.get("bundle") or "").lower()
        pid = app.get("pid")
        if pid in exclude_pids or bundle.startswith(OWN_BUNDLE):
            continue
        users.append(bundle or f"pid:{pid}")
    return users
