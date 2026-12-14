"""Voice input transcribed on this server (awareness core, phase D: presence).

Browsers with speech recognition of their own (Chrome, Edge, Safari) transcribe on the device or
with their vendor. The desktop app's web view and Firefox have none, so they record a short clip
and the API hands it to the `voice` worker, which runs the same faster-whisper model as meeting
recordings. The clip is decoded and transcribed in memory and never stored; only the text goes
back, through a Redis list the waiting API request reads (no Celery result backend is needed).
"""

from __future__ import annotations

import json
import time
from typing import Any

from app.recordings.service import SAMPLE_RATE, decode_upload
from app.recordings.stt import get_voice_engine

MAX_SECONDS = 60
RESULT_TTL = 120  # seconds a result waits for its request


def result_key(job_id: str) -> str:
    return f"voice:result:{job_id}"


def transcribe_clip(data: bytes) -> dict[str, Any]:
    started = time.monotonic()
    samples, truncated = decode_upload(data, MAX_SECONDS)
    seconds = round(samples.size / SAMPLE_RATE, 2)
    if samples.size < SAMPLE_RATE // 4:  # under a quarter of a second: nothing said
        return {"text": "", "seconds": seconds, "truncated": False, "took": 0.0}
    segments = get_voice_engine().transcribe(samples, SAMPLE_RATE)
    text = " ".join(s.text for s in segments).strip()
    return {
        "text": text,
        "seconds": seconds,
        "truncated": truncated,
        "took": round(time.monotonic() - started, 2),
    }


def encode_result(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)
