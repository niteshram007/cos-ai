"""Speech-to-text for recordings: a small engine interface, the faster-whisper engine used in
production, and speaker labelling for two-channel desktop recordings.

faster-whisper (and its models) are only installed in the transcription worker image (the `stt`
extra); tests install a fake engine with `set_engine()`.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from app.core.config import get_settings


@dataclass
class Segment:
    start: float  # seconds
    end: float
    text: str


class Engine(Protocol):
    def transcribe(self, samples: np.ndarray, sample_rate: int) -> list[Segment]:
        """`samples`: mono float32 in [-1, 1] at `sample_rate` (16 kHz)."""
        ...


class FasterWhisperEngine:
    def __init__(self, model: str, compute_type: str, threads: int, language: str | None) -> None:
        from faster_whisper import WhisperModel  # stt extra; imported lazily

        self._model = WhisperModel(
            model, device="cpu", compute_type=compute_type, cpu_threads=threads
        )
        self._language = language

    def transcribe(self, samples: np.ndarray, sample_rate: int) -> list[Segment]:
        if sample_rate != 16_000:
            raise ValueError("faster-whisper expects 16 kHz audio")
        segments, _info = self._model.transcribe(
            samples, language=self._language, beam_size=1, vad_filter=True
        )
        return [Segment(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]


_engine: Engine | None = None
_lock = threading.Lock()


def set_engine(engine: Engine | None) -> None:
    """Install an engine (tests) or clear the cached one."""
    global _engine
    with _lock:
        _engine = engine


def get_engine() -> Engine:
    global _engine
    with _lock:
        if _engine is None:
            s = get_settings()
            _engine = FasterWhisperEngine(
                s.stt_model, s.stt_compute_type, s.stt_threads, s.stt_language
            )
        return _engine


_voice_engine: Engine | None = None


def get_voice_engine() -> Engine:
    """The engine for short voice clips (app.recordings.voice): the recordings engine unless
    `voice_stt_model` names a different model."""
    global _voice_engine
    s = get_settings()
    if not s.voice_stt_model or s.voice_stt_model == s.stt_model:
        return get_engine()
    with _lock:
        if _voice_engine is None:
            _voice_engine = FasterWhisperEngine(
                s.voice_stt_model, s.stt_compute_type, s.stt_threads, s.stt_language
            )
        return _voice_engine


# --- speaker labels --------------------------------------------------------------------------
# Desktop recordings keep the microphone (the person recording) on channel 0 and the computer's
# sound (everyone else on the call) on channel 1. Comparing their loudness per segment tells the
# two sides apart without a diarization model. The microphone also picks up the speakers a
# little, so channel 0 must be clearly louder to count as the person recording.
MIC_DOMINANCE = 1.5


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if x.size else 0.0


def label_segments(
    segments: list[Segment],
    stereo: np.ndarray | None,
    sample_rate: int,
    *,
    me: str,
    others: str,
) -> list[tuple[str | None, Segment]]:
    """Pair each segment with a speaker name. `stereo`: (n, 2) desktop samples (int16 or float;
    only the ratio between channels matters), or None for single-channel audio (uploads), whose
    segments get no speaker."""
    if stereo is None or stereo.ndim != 2 or stereo.shape[1] < 2:
        return [(None, s) for s in segments]
    out: list[tuple[str | None, Segment]] = []
    for seg in segments:
        a = max(0, int(seg.start * sample_rate))
        b = min(stereo.shape[0], max(a + 1, int(seg.end * sample_rate)))
        mic, system = _rms(stereo[a:b, 0]), _rms(stereo[a:b, 1])
        out.append((me if mic > system * MIC_DOMINANCE else others, seg))
    return out
