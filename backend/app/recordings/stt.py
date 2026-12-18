"""Speech-to-text for recordings: a small engine interface, the faster-whisper engine used in
production, and speaker labelling for two-channel desktop recordings.

faster-whisper (and its models) are only installed in the transcription worker image (the `stt`
extra); tests install a fake engine with `set_engine()`.
"""

from __future__ import annotations

import gc
import inspect
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from app.core.config import get_settings


@dataclass
class Segment:
    start: float  # seconds
    end: float
    text: str


@dataclass(frozen=True)
class Prompt:
    """What a recording is probably about, so Whisper spells names and terms the way the
    meeting does. `text` reads like the start of a transcript (Whisper's `initial_prompt`);
    `hotwords` is the bare list of names (faster-whisper keeps it in every 30-second window,
    where the initial prompt only steers the first ones)."""

    text: str
    hotwords: str | None = None


class Engine(Protocol):
    def transcribe(
        self, samples: np.ndarray, sample_rate: int, prompt: Prompt | None = None
    ) -> list[Segment]:
        """`samples`: mono float32 in [-1, 1] at `sample_rate` (16 kHz). `prompt` is optional
        context; engines written before it existed (two arguments) still work through
        `run_engine`."""
        ...


def _accepts_prompt(engine: Engine) -> bool:
    try:
        return "prompt" in inspect.signature(engine.transcribe).parameters
    except (TypeError, ValueError):
        return False


def run_engine(
    engine: Engine, samples: np.ndarray, sample_rate: int, prompt: Prompt | None = None
) -> list[Segment]:
    """Call `engine`, passing the prompt only to engines that take one."""
    if prompt is not None and _accepts_prompt(engine):
        return engine.transcribe(samples, sample_rate, prompt=prompt)
    return engine.transcribe(samples, sample_rate)


# Whisper's prompt window is 224 tokens and shares the 448-token context with the text being
# decoded; names tokenise poorly (2-3 characters a token), so both parts stay well inside it.
PROMPT_MAX_CHARS = 300
HOTWORDS_MAX_CHARS = 160
MAX_NAMES = 12


def _clean(text: str | None) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    # Mail/calendar prefixes add nothing a speaker would say.
    return re.sub(r"^(?:(?:re|fw|fwd|aw)\s*:\s*|\[[^\]]{1,20}\]\s*)+", "", text, flags=re.I)


def _join(names: list[str], limit: int) -> str:
    out: list[str] = []
    for n in names:
        if len(", ".join([*out, n])) > limit:
            break
        out.append(n)
    return ", ".join(out)


def build_prompt(
    subject: str | None, names: Iterable[str | None], me: str | None = None
) -> Prompt | None:
    """A short context prompt from a meeting's subject and the people in it (the person who
    recorded first). None when there is nothing useful to say."""
    seen: set[str] = set()
    people: list[str] = []
    for n in [me, *names]:
        n = _clean(n)
        # Display names only: an email address is never said aloud.
        if not n or "@" in n or n.lower() in seen:
            continue
        seen.add(n.lower())
        people.append(n[:60])
        if len(people) >= MAX_NAMES:
            break
    subject = _clean(subject)[:150]
    if not subject and not people:
        return None
    lead = f"Meeting: {subject}." if subject else "Meeting."
    room = PROMPT_MAX_CHARS - len(lead) - len(" Attendees: .")
    who = _join(people, max(room, 0))
    text = f"{lead} Attendees: {who}." if who else lead
    hotwords = _join(people, HOTWORDS_MAX_CHARS) or None
    return Prompt(text=text, hotwords=hotwords)


# The end of what was said just before a window, added to its prompt: Whisper conditions on the
# previous text inside one file, and this carries that across the windows a recording is cut
# into (spelling, names, sentence flow at the cut).
PREVIOUS_TEXT_MAX_CHARS = 200


def with_previous_text(prompt: Prompt | None, previous: str) -> Prompt | None:
    """`prompt` followed by the last ~200 characters of `previous` (cut at a word)."""
    tail = re.sub(r"\s+", " ", previous or "").strip()
    if len(tail) > PREVIOUS_TEXT_MAX_CHARS:
        tail = tail[-PREVIOUS_TEXT_MAX_CHARS:]
        tail = tail.split(" ", 1)[1] if " " in tail else tail
    if not tail:
        return prompt
    if prompt is None:
        return Prompt(text=tail)
    return Prompt(text=f"{prompt.text} {tail}", hotwords=prompt.hotwords)


class FasterWhisperEngine:
    def __init__(
        self,
        model: str,
        compute_type: str,
        threads: int,
        language: str | None,
        beam_size: int = 1,
    ) -> None:
        from faster_whisper import WhisperModel  # stt extra; imported lazily

        self._model = WhisperModel(
            model, device="cpu", compute_type=compute_type, cpu_threads=threads
        )
        self._language = language
        self._beam_size = beam_size
        # `hotwords` arrived in faster-whisper 1.0; pass it only where the installed one has it.
        self._hotwords = "hotwords" in inspect.signature(self._model.transcribe).parameters

    def transcribe(
        self, samples: np.ndarray, sample_rate: int, prompt: Prompt | None = None
    ) -> list[Segment]:
        if sample_rate != 16_000:
            raise ValueError("faster-whisper expects 16 kHz audio")
        extra: dict[str, str] = {}
        if prompt is not None:
            extra["initial_prompt"] = prompt.text
            if prompt.hotwords and self._hotwords:
                extra["hotwords"] = prompt.hotwords
        segments, _info = self._model.transcribe(
            samples,
            language=self._language,
            beam_size=self._beam_size,
            vad_filter=True,
            **extra,
        )
        return [Segment(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]


_engine: Engine | None = None
_engine_model: str | None = None  # the model `_engine` runs
_installed = False  # an engine given to set_engine() (tests) serves every model and voice clips
_lock = threading.Lock()


def set_engine(engine: Engine | None) -> None:
    """Install an engine (tests) or clear the cached one."""
    global _engine, _engine_model, _installed
    with _lock:
        _engine, _engine_model = engine, None
        _installed = engine is not None


def upload_model() -> str:
    """The model for uploaded files: `stt_upload_model` ("small"), or `stt_model` when empty."""
    s = get_settings()
    return s.stt_upload_model or s.stt_model


def get_engine(model: str | None = None) -> Engine:
    """The recordings engine for `model` (default `stt_model`). One model is kept in memory at a
    time: the transcriber's 3 GB cap holds large-v3-turbo (~2.2 GB at peak) or small, not both,
    so asking for another model first releases the current one, then loads the new one (a few
    seconds; the transcribe worker runs one task at a time, so nothing else is using it)."""
    global _engine, _engine_model
    s = get_settings()
    model = model or s.stt_model
    with _lock:
        if _installed and _engine is not None:
            return _engine
        if _engine is not None and _engine_model == model:
            return _engine
        if _engine is not None:
            _engine, _engine_model = None, None
            gc.collect()  # drop the old CTranslate2 model before the new one is allocated
        _engine = FasterWhisperEngine(
            model, s.stt_compute_type, s.stt_threads, s.stt_language, s.stt_beam_size
        )
        _engine_model = model
        return _engine


_voice_engine: Engine | None = None
VOICE_DEFAULT_MODEL = "small"


def voice_model() -> str:
    return get_settings().voice_stt_model or VOICE_DEFAULT_MODEL


def get_voice_engine() -> Engine:
    """The engine for short voice clips (app.recordings.voice): `voice_stt_model` ("small"
    unless set), greedy, so a clip comes back in seconds; the recordings engine when both name
    the same model."""
    global _voice_engine
    s = get_settings()
    if _installed or voice_model() == s.stt_model:
        return get_engine()
    with _lock:
        if _voice_engine is None:
            _voice_engine = FasterWhisperEngine(
                voice_model(), s.stt_compute_type, s.stt_threads, s.stt_language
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
