"""macOS recording through the cos-audio-mac helper, tested against a fake helper that speaks
the same protocol (the real one is Swift and only builds on a Mac)."""

from __future__ import annotations

import json
import sys
import textwrap

import pytest

from cos_runtime import autorecord, macaudio, recorder
from cos_runtime.recorder import RecorderError

FAKE = textwrap.dedent(
    """\
    import json, os, sys, time
    mode = os.environ.get("FAKE_MODE", "ok")
    cmd = sys.argv[1]
    if cmd == "mic-users":
        print(json.dumps({"supported": True, "apps": [
            {"bundle": "com.microsoft.teams2", "pid": 501},
            {"bundle": "ai.chiefofstaff.desktop", "pid": 502},
            {"bundle": "", "pid": int(os.environ.get("FAKE_OWN_PID", "0"))},
        ]}))
        sys.exit(0)
    assert cmd == "record"
    if mode == "denied":
        sys.stderr.write("ERROR screen-recording screen and system audio recording is off\\n")
        sys.exit(2)
    if mode == "hang":
        time.sleep(30)
    sys.stderr.write("READY\\n"); sys.stderr.flush()
    # 1 s of audio: frame n = (n, -n) as int16 little-endian, in 100 ms writes.
    for block in range(10):
        out = bytearray()
        for n in range(block * 1600, (block + 1) * 1600):
            out += (n % 30000).to_bytes(2, "little", signed=True)
            out += (-(n % 30000)).to_bytes(2, "little", signed=True)
        sys.stdout.buffer.write(out); sys.stdout.buffer.flush()
    if mode == "die":
        sys.stderr.write("ERROR system-audio the system audio capture stopped\\n")
        sys.exit(3)
    sys.stdin.read()  # until the runtime closes our stdin
    """
)


@pytest.fixture
def helper(tmp_path, monkeypatch):
    path = tmp_path / "cos-audio-mac"
    path.write_text(f"#!{sys.executable}\n" + FAKE)
    path.chmod(0o755)
    monkeypatch.setenv("COS_MAC_AUDIO_HELPER", str(path))
    return path


def test_records_the_helpers_stream_and_stops_it(helper):
    src = macaudio.MacHelperSource(helper, start_timeout=10)
    src.start()
    proc = src._proc
    assert proc is not None and proc.pid in macaudio._active_pids
    first = src.read(1600)
    assert len(first) == 1600 * recorder.FRAME_BYTES
    assert first[:8] == b"\x00\x00\x00\x00\x01\x00\xff\xff"  # frames (0, 0), (1, -1)
    second = src.read(3200)
    assert int.from_bytes(second[:2], "little", signed=True) == 1600  # in order, nothing lost
    src.stop()
    assert proc.poll() is not None and proc.pid not in macaudio._active_pids
    src.stop()  # twice is harmless


def test_permission_errors_are_explained(helper, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "denied")
    src = macaudio.MacHelperSource(helper, start_timeout=10)
    with pytest.raises(RecorderError, match="Screen & System Audio Recording"):
        src.start()
    assert src._proc is None


def test_a_helper_that_never_starts_times_out(helper, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    src = macaudio.MacHelperSource(helper, start_timeout=0.5)
    with pytest.raises(RecorderError, match="didn't start in time"):
        src.start()
    assert src._proc is None


def test_a_helper_that_dies_mid_recording_ends_the_capture(helper, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "die")
    src = macaudio.MacHelperSource(helper, start_timeout=10)
    src.start()
    src.read(16000)  # the second it sent
    with pytest.raises(RecorderError, match="capture failed|stopped"):
        src.read(1600)
    src.stop()


def test_helper_path_and_default_source(helper, monkeypatch, tmp_path):
    assert macaudio.helper_path() == helper
    monkeypatch.setattr(recorder.sys, "platform", "darwin")
    assert isinstance(recorder.default_source(), macaudio.MacHelperSource)
    monkeypatch.setenv("COS_MAC_AUDIO_HELPER", str(tmp_path / "missing"))
    monkeypatch.setattr(macaudio.sys, "executable", str(tmp_path / "elsewhere" / "cos-runtime"))
    assert macaudio.helper_path() is None
    with pytest.raises(RecorderError, match="can't record on macOS"):
        recorder.default_source()


def test_mic_users_on_macos(helper, monkeypatch):
    monkeypatch.setenv("FAKE_OWN_PID", "777")
    macaudio._active_pids.add(777)  # our own recording helper
    try:
        users = macaudio.MacDetector(helper).mic_users()
    finally:
        macaudio._active_pids.discard(777)
    assert users == ["com.microsoft.teams2"]  # not our app, not our helper
    assert autorecord.classify(users) == ("com.microsoft.teams2", None)
    monkeypatch.setattr(autorecord.sys, "platform", "darwin")
    assert isinstance(autorecord.default_detector(), macaudio.MacDetector)


def test_parse_mic_users():
    raw = json.dumps(
        {"supported": True, "apps": [{"bundle": "us.zoom.xos", "pid": 9}, {"bundle": "", "pid": 4}]}
    )
    assert macaudio.parse_mic_users(raw, set()) == ["us.zoom.xos", "pid:4"]
    assert macaudio.parse_mic_users(raw, {9}) == ["pid:4"]
    assert macaudio.parse_mic_users(json.dumps({"supported": False, "apps": []}), set()) is None
    assert macaudio.parse_mic_users("not json", set()) is None
    # macOS bundle ids match the meeting apps and browsers.
    for bundle in (
        "com.microsoft.teams2",
        "us.zoom.xos",
        "cisco-systems.spark",
        "com.tinyspeck.slackmacgap",
    ):
        assert autorecord.classify([bundle])[0] == bundle
    for bundle in (
        "com.google.chrome",
        "com.apple.safari",
        "com.microsoft.edgemac",
        "company.thebrowser.browser",
    ):
        assert autorecord.classify([bundle]) == (None, bundle)
