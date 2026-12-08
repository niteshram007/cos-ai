"""Capture probe for Windows (meeting-recording spike, master plan phase 1, week 1).

Records N seconds of SYSTEM AUDIO (WASAPI loopback of the default speakers: Teams, Zoom, Meet,
a browser) and the default MICROPHONE at the same time, into system-audio.wav and
microphone.wav in the current folder. No bot, no meeting-app integration.

    py -3.12 -m venv .venv
    .venv\\Scripts\\pip install soundcard numpy
    .venv\\Scripts\\python capture_windows.py 20

During the run, play a video or join a test call and speak. If Windows asks for microphone
access, allow it (Settings > Privacy & security > Microphone > let desktop apps access).
If you see an error about numpy.fromstring, run: .venv\\Scripts\\pip install "numpy<2".
"""

from __future__ import annotations

import sys
import threading
import wave

import numpy as np
import soundcard as sc

RATE = 48_000


def write_wav(path: str, data: np.ndarray) -> None:
    pcm = (np.clip(data, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(pcm.shape[1] if pcm.ndim > 1 else 1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def record(device, path: str, seconds: float, results: dict) -> None:
    try:
        with device.recorder(samplerate=RATE, channels=2) as rec:
            data = rec.record(numframes=int(RATE * seconds))
        write_wav(path, data)
        results[path] = (len(data) / RATE, float(np.sqrt(np.mean(np.square(data)))))
    except Exception as exc:  # report and keep the other recording going
        results[path] = exc


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0
    speaker = sc.default_speaker()
    loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
    mic = sc.default_microphone()
    print(f"System audio from: {speaker.name}")
    print(f"Microphone:        {mic.name}")
    print(f"Recording {seconds:.0f} s. Play something and speak...")

    results: dict = {}
    threads = [
        threading.Thread(target=record, args=(loopback, "system-audio.wav", seconds, results)),
        threading.Thread(target=record, args=(mic, "microphone.wav", seconds, results)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok = True
    for path in ("system-audio.wav", "microphone.wav"):
        r = results.get(path)
        if isinstance(r, Exception) or r is None:
            print(f"{path}: FAILED: {r}")
            ok = False
            continue
        length, level = r
        silent = level < 0.001
        ok = ok and not silent
        print(f"{path}: {length:.1f} s, level {level:.4f}{'  (silent!)' if silent else ''}")
    print("PASS" if ok else "CHECK: a file is silent or failed (was audio playing / were you speaking?)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
