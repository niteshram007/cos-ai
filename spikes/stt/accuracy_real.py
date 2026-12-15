"""Accuracy on a real meeting (master plan, phase 1 spike, last open item).

Measures what production actually produces for a consented meeting recording:
- word error rate of the stored transcript (faster-whisper "small", the production model);
- speaker attribution: the share of words given to the right side. Desktop recordings label
  each turn as the person recording or "the others" by which channel is louder
  (app.recordings.stt.label_segments); uploads have no speakers.

Targets (master plan, success metrics): word error rate under 12%; 90% right speaker.

Three steps. The first two run on the server inside the transcriber container (it has the app
code, faster-whisper and the model cache), so the audio never leaves the server. Its filesystem
is read-only apart from /tmp, so the script is piped in on stdin.

  On the server (ssh user@172.16.5.123), with this file copied to ~/acc.py:
    C=chief-of-staff-prod-transcriber-1

  1. export: the stored transcript (hypothesis.txt) and the audio (audio.wav) of one recording
     (its id is in the meeting page's URL; desktop recordings or uploads, within 30 days)
       docker exec -i $C python - export <recording-id> --out /tmp/acc < ~/acc.py
  2. draft: a reference to correct by hand, from the more accurate large-v3-turbo model with
     beam search, labelled the same way. It comes from a different model than the one being
     scored, so the correction is not anchored on its mistakes. The first run downloads the
     model (1.6 GB) into the model volume; it needs about 2.2 GB of memory in the transcriber's
     3 GB cap, so run it out of hours when no recording is being transcribed
     (about 30 minutes per hour of audio).
       docker exec -i $C nice -n 19 python - draft /tmp/acc < ~/acc.py
     Copy the files out, then remove them from the container:
       docker exec $C cat /tmp/acc/reference-draft.txt > reference-draft.txt
       docker exec $C cat /tmp/acc/hypothesis.txt > hypothesis.txt
       docker exec $C rm -rf /tmp/acc
     Correct reference-draft.txt while listening to the recording in the app: fix the words and
     the speaker of each line, keep the "[mm:ss] Speaker: text" lines, and save it as
     reference.txt. For an upload (no speakers), only the words matter.
  3. score: anywhere (plain Python, no packages)
       python3 spikes/stt/accuracy_real.py score reference.txt hypothesis.txt --json result.json
     --same A=B treats speaker name A as B (if you renamed a side while correcting).

Tested 15 Dec 2026: scoring on a hand-checked example; export and draft in the production
transcriber container (unknown id refused; a 5-second synthetic stereo clip drafted with the
small model). No real recording existed yet, so no accuracy result.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

LINE = re.compile(r"^\s*\[(?:\d+:)?\d{1,2}:\d{2}\]\s*([^:]{1,120}):\s*(.*)$")


# --- scoring (no dependencies) ----------------------------------------------------------------
def normalise(text: str) -> list[str]:
    """Lower case, no punctuation; numbers and apostrophes kept (as bench_stt.py)."""
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return [w.strip("'") for w in text.split() if w.strip("'")]


def parse(text: str) -> list[tuple[str, str]]:
    """(speaker, word) for every word of a "[mm:ss] Speaker: text" transcript. Lines that do
    not match continue the previous speaker."""
    out: list[tuple[str, str]] = []
    speaker = "Unknown"
    for raw in text.splitlines():
        m = LINE.match(raw)
        if m:
            speaker, body = m.group(1).strip(), m.group(2)
        else:
            body = raw
        out += [(speaker, w) for w in normalise(body)]
    return out


def align(ref: list[str], hyp: list[str]) -> list[tuple[int | None, int | None]]:
    """Minimum-edit alignment: pairs of (ref index, hyp index); None for an insertion or a
    deletion. O(n*m) time; a byte per cell for the back-trace."""
    n, m = len(ref), len(hyp)
    prev = list(range(m + 1))
    back = [bytearray(m + 1) for _ in range(n + 1)]  # 0 diag, 1 up (deletion), 2 left (insertion)
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        back[i][0] = 1
        r = ref[i - 1]
        for j in range(1, m + 1):
            diag = prev[j - 1] + (r != hyp[j - 1])
            up = prev[j] + 1
            left = cur[j - 1] + 1
            if diag <= up and diag <= left:
                cur[j], back[i][j] = diag, 0
            elif up <= left:
                cur[j], back[i][j] = up, 1
            else:
                cur[j], back[i][j] = left, 2
        prev = cur
    pairs: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i or j:
        b = back[i][j]
        if b == 0:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif b == 1:
            pairs.append((i - 1, None))
            i -= 1
        else:
            pairs.append((None, j - 1))
            j -= 1
    pairs.reverse()
    return pairs


def score(reference: str, hypothesis: str, speaker_map: dict[str, str] | None = None) -> dict:
    ref, hyp = parse(reference), parse(hypothesis)
    rw, hw = [w for _, w in ref], [w for _, w in hyp]
    pairs = align(rw, hw)
    subs = sum(1 for i, j in pairs if i is not None and j is not None and rw[i] != hw[j])
    dels = sum(1 for i, j in pairs if j is None)
    ins = sum(1 for i, j in pairs if i is None)
    speaker_map = speaker_map or {}

    def same(a: str, b: str) -> bool:
        return speaker_map.get(a.lower(), a.lower()) == speaker_map.get(b.lower(), b.lower())

    paired = [(i, j) for i, j in pairs if i is not None and j is not None]
    right = sum(1 for i, j in paired if same(ref[i][0], hyp[j][0]))
    per: dict[str, dict[str, int]] = {}
    for i, j in paired:
        s = per.setdefault(ref[i][0], {"words": 0, "right_speaker": 0})
        s["words"] += 1
        s["right_speaker"] += int(same(ref[i][0], hyp[j][0]))
    wer = (subs + dels + ins) / max(1, len(rw))
    spk = right / max(1, len(paired))
    return {
        "reference_words": len(rw),
        "hypothesis_words": len(hw),
        "substitutions": subs,
        "deletions": dels,
        "insertions": ins,
        "word_error_rate": round(wer, 4),
        "right_speaker": round(spk, 4),
        "by_reference_speaker": per,
        "targets": {"word_error_rate_under": 0.12, "right_speaker_at_least": 0.90},
        "pass": {"word_error_rate": wer < 0.12, "right_speaker": spk >= 0.90},
    }


# --- server steps (inside the transcriber image) ----------------------------------------------
def _export(recording_id: str, out: Path) -> None:
    import asyncio
    import uuid
    import wave

    import numpy as np

    async def run() -> None:
        from app.db.models import Recording, SourceItem
        from app.db.session import get_sessionmaker
        from app.recordings.service import SAMPLE_RATE, decode_upload, load_pcm, original_bytes

        async with get_sessionmaker()() as db:
            rec = await db.get(Recording, uuid.UUID(recording_id))
            if rec is None or rec.transcript_item_id is None:
                sys.exit("no transcribed recording with that id")
            if rec.audio_deleted_at is not None:
                sys.exit("the audio of this recording was already removed (kept 30 days)")
            item = await db.get(SourceItem, rec.transcript_item_id)
            out.mkdir(parents=True, exist_ok=True)
            (out / "hypothesis.txt").write_text(item.body_text or "")
            if rec.origin == "desktop":
                pcm = load_pcm(rec)  # int16 (frames, 2): microphone, system audio
            else:  # uploads are mono: word error rate only, no speakers
                mono, _ = decode_upload(original_bytes(rec), 4 * 3600)
                pcm = (np.clip(mono, -1, 1) * 32767).astype("<i2").reshape(-1, 1)
            with wave.open(str(out / "audio.wav"), "wb") as w:
                w.setnchannels(pcm.shape[1] if pcm.ndim == 2 else 1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes(np.ascontiguousarray(pcm).tobytes())
            lines = (item.body_text or "").splitlines()
            speakers = sorted({m.group(1) for m in map(LINE.match, lines) if m})
            (out / "meta.json").write_text(
                json.dumps({"recording": recording_id, "speakers": speakers, "origin": rec.origin})
            )
            print(f"exported {pcm.shape[0] / SAMPLE_RATE / 60:.1f} min, speakers {speakers} -> {out}")

    asyncio.run(run())


def _draft(folder: Path, model: str, threads: int) -> None:
    import wave

    import numpy as np
    from faster_whisper import WhisperModel

    from app.connectors.microsoft.transcripts import render_turns
    from app.recordings.service import SAMPLE_RATE, to_turns
    from app.recordings.stt import Segment, label_segments

    meta = json.loads((folder / "meta.json").read_text())
    with wave.open(str(folder / "audio.wav")) as w:
        ch = w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, ch)
    mono = pcm.astype(np.float32).mean(axis=1) / 32768.0
    started = time.monotonic()
    engine = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
    from app.core.config import get_settings

    segs, _ = engine.transcribe(mono, language=get_settings().stt_language, beam_size=5, vad_filter=True)
    segments = [Segment(s.start, s.end, s.text.strip()) for s in segs if s.text.strip()]
    # Use the stored transcript's names so scoring compares like with like: the first stored
    # name is put on the microphone side; check it against hypothesis.txt and swap if needed.
    speakers = meta["speakers"] or ["Me", "Others"]
    me, others = speakers[0], speakers[-1]
    labelled = label_segments(segments, pcm if ch == 2 else None, SAMPLE_RATE, me=me, others=others)
    (folder / "reference-draft.txt").write_text(render_turns(to_turns(labelled)) + "\n")
    print(
        f"draft written with {model} in {(time.monotonic() - started) / 60:.1f} min: "
        f"{folder / 'reference-draft.txt'} (speakers {me!r} = microphone, {others!r} = others; "
        "check which is which against the stored transcript)"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("recording_id")
    e.add_argument("--out", type=Path, default=Path("/tmp/acc"))
    d = sub.add_parser("draft")
    d.add_argument("folder", type=Path)
    d.add_argument("--model", default="large-v3-turbo")
    d.add_argument("--threads", type=int, default=1)
    s = sub.add_parser("score")
    s.add_argument("reference", type=Path)
    s.add_argument("hypothesis", type=Path)
    s.add_argument(
        "--same", action="append", default=[], metavar="A=B",
        help="treat speaker name A as B (e.g. a corrected name for the same side)",
    )
    s.add_argument("--json", dest="json_out", type=Path)
    a = p.parse_args()
    if a.cmd == "export":
        _export(a.recording_id, a.out)
    elif a.cmd == "draft":
        _draft(a.folder, a.model, a.threads)
    else:
        mapping = {k.lower(): v.lower() for k, v in (x.split("=", 1) for x in a.same)}
        result = score(a.reference.read_text(), a.hypothesis.read_text(), mapping)
        print(json.dumps(result, indent=2))
        if a.json_out:
            a.json_out.write_text(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
