#!/usr/bin/env python3
"""Build a public test recording for bench_stt.py from a LibriSpeech parquet file.

    python make_librispeech_sample.py validation.parquet   # -> sample.wav, reference.txt

The parquet comes from the Hugging Face dataset hf-internal-testing/librispeech_asr_dummy
(clean/validation-00000-of-00001.parquet, ~9 MB): read English speech with exact transcripts.
Clips are decoded with PyAV (installed with faster-whisper), resampled to 16 kHz mono and joined
with 0.6 s of silence. Read speech is cleaner than a meeting, so the word error rate is a lower
bound; speed (real-time factor) carries over to meetings.

Needs: pyarrow, av (both pip-installable).
"""

from __future__ import annotations

import io
import sys
import wave

import av
import numpy as np
import pyarrow.parquet as pq

RATE = 16_000


def decode(data: bytes) -> np.ndarray:
    with av.open(io.BytesIO(data)) as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        chunks = []
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def main() -> int:
    table = pq.read_table(sys.argv[1]).to_pylist()
    silence = np.zeros(int(RATE * 0.6), dtype=np.int16)
    pcm, texts = [], []
    for row in table:
        audio = row["audio"]
        data = audio.get("bytes") if isinstance(audio, dict) else None
        if not data:
            continue
        pcm += [decode(data), silence]
        texts.append(str(row["text"]).strip())
    joined = np.concatenate(pcm).astype("<i2")
    with wave.open("sample.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(joined.tobytes())
    with open("reference.txt", "w") as f:
        f.write(" ".join(texts) + "\n")
    print(f"sample.wav: {len(texts)} clips, {len(joined) / RATE / 60:.1f} min; reference.txt: {sum(len(t.split()) for t in texts)} words")
    return 0


if __name__ == "__main__":
    sys.exit(main())
