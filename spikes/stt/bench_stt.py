#!/usr/bin/env python3
"""Speech-to-text benchmark for the meeting-recording spike (master plan, phase 1, week 1).

Measures how fast and how accurately faster-whisper models transcribe on THIS machine, so we
can decide whether on-prem transcription on the production server is viable without a GPU.

    python bench_stt.py meeting.wav --models small medium large-v3-turbo --threads 4
    python bench_stt.py sample.flac --reference sample.txt --models tiny base --json out.json

Each model runs in its own child process, so peak memory is measured per model and a crash in
one model doesn't stop the rest. On a shared server, run it at low priority and cap threads:

    nice -n 19 python bench_stt.py meeting.wav --threads 4

Output per model: audio length, load time, transcription time, real-time factor (RTF:
processing seconds per audio second; under 1.0 is faster than real time), minutes to process a
60-minute meeting, peak memory, and word error rate when --reference is given.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import resource
import subprocess
import sys
import time
from pathlib import Path


def normalise(text: str) -> list[str]:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return text.split()


def word_error_rate(reference: str, hypothesis: str) -> float:
    """Levenshtein distance over words / reference length (no third-party dependency)."""
    ref, hyp = normalise(reference), normalise(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def load_audio(path: str):
    """16 kHz mono 16-bit WAV → float32 samples, read with the stdlib.

    Passing samples instead of a path skips faster-whisper's own PyAV decoding, which breaks
    when pip pairs it with a PyAV release that changed `av.open()` (seen with PyAV 16). Any
    other file is handed to faster-whisper as a path.
    """
    import wave

    import numpy as np

    if not path.lower().endswith(".wav"):
        return path
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16_000, 1, 2):
            return path
        frames = w.readframes(w.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def run_one(args: argparse.Namespace) -> dict:
    """Child process: load one model, transcribe, report. Prints one JSON line."""
    from faster_whisper import WhisperModel  # imported here so the parent needs no deps

    t0 = time.perf_counter()
    model = WhisperModel(
        args.single, device="cpu", compute_type=args.compute_type, cpu_threads=args.threads
    )
    load_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    segments, info = model.transcribe(
        load_audio(args.audio),
        language=args.language,
        beam_size=args.beam,
        vad_filter=args.vad,
    )
    text = " ".join(s.text.strip() for s in segments)  # segments is lazy: this does the work
    transcribe_s = time.perf_counter() - t1

    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_mb = peak_kb / 1024 if sys.platform != "darwin" else peak_kb / (1024 * 1024)
    out = {
        "model": args.single,
        "compute_type": args.compute_type,
        "threads": args.threads,
        "beam": args.beam,
        "vad": args.vad,
        "audio_s": round(info.duration, 1),
        "language": info.language,
        "load_s": round(load_s, 1),
        "transcribe_s": round(transcribe_s, 1),
        "rtf": round(transcribe_s / info.duration, 3) if info.duration else None,
        "peak_mb": round(peak_mb),
        "text": text,
    }
    if out["rtf"] is not None:
        out["min_per_60min_meeting"] = round(out["rtf"] * 60, 1)
    if args.reference:
        out["wer"] = round(word_error_rate(Path(args.reference).read_text(), text), 3)
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("audio", help="audio or video file (anything ffmpeg/PyAV can decode)")
    p.add_argument("--models", nargs="+", default=["small", "medium", "large-v3-turbo"])
    p.add_argument("--compute-type", default="int8", help="int8 (fastest on CPU), int8_float32, float32")
    p.add_argument("--threads", type=int, default=min(4, os.cpu_count() or 1))
    p.add_argument("--beam", type=int, default=1, help="1 = greedy (fast); 5 = more accurate, slower")
    p.add_argument("--language", default="en", help="language code, or 'auto' to detect")
    p.add_argument("--no-vad", dest="vad", action="store_false", help="disable silence skipping")
    p.add_argument("--reference", help="plain-text reference transcript, for word error rate")
    p.add_argument("--json", dest="json_out", help="write all results to this file")
    p.add_argument("--single", help=argparse.SUPPRESS)  # child-process mode
    args = p.parse_args()
    if args.language == "auto":
        args.language = None

    if args.single:
        print(json.dumps(run_one(args)))
        return 0

    results = []
    for model in args.models:
        cmd = [sys.executable, __file__, args.audio, "--single", model,
               "--compute-type", args.compute_type, "--threads", str(args.threads),
               "--beam", str(args.beam), "--language", args.language or "auto"]
        if not args.vad:
            cmd.append("--no-vad")
        if args.reference:
            cmd += ["--reference", args.reference]
        print(f"==> {model} ({args.compute_type}, {args.threads} threads, beam {args.beam})", flush=True)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"    failed:\n{proc.stderr.strip()[-2000:]}", flush=True)
            results.append({"model": model, "error": proc.stderr.strip()[-500:]})
            continue
        r = json.loads(proc.stdout.strip().splitlines()[-1])
        results.append(r)
        wer = f"  WER {r['wer']:.1%}" if "wer" in r else ""
        print(f"    audio {r['audio_s']}s  load {r['load_s']}s  transcribe {r['transcribe_s']}s  "
              f"RTF {r['rtf']}  -> {r.get('min_per_60min_meeting')} min per 60-min meeting  "
              f"peak {r['peak_mb']} MB{wer}", flush=True)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2) + "\n")
        print(f"results: {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
