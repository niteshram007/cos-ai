# Spikes: meeting recording (master plan, phase 1, week 1)

Throwaway experiments that answer two questions before we build the recorder:

1. **Can the production server transcribe meetings fast enough without a GPU?**
   Pass: a 60-minute meeting is transcribed in **15 minutes or less** (real-time factor 0.25 or
   lower) with a word error rate under **12%**, without slowing the live app.
2. **Can the desktop app capture system audio and the microphone on macOS and Windows?**
   Pass: both files are about the requested length and both have sound.

Nothing here ships. The production code will live in `apps/desktop/runtime/` and
`backend/app/workers/` once the spike answers these.

## 1. Speech-to-text benchmark — `stt/bench_stt.py`

Uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CTranslate2, int8 on CPU).
Each model runs in its own process; output is load time, transcription time, real-time factor,
minutes per 60-minute meeting, peak memory, and word error rate when a reference transcript is
given.

**Test audio.** Use a real internal meeting recording of 10–30 minutes, recorded **with everyone's
consent**, plus a hand-corrected transcript as `reference.txt` for the error rate. Synthetic or
read-aloud speech flatters the numbers.

**Locally (any machine with Python 3.10+):**

```bash
python3 -m venv .venv && .venv/bin/pip install faster-whisper
.venv/bin/python spikes/stt/bench_stt.py meeting.m4a --reference reference.txt --models small medium large-v3-turbo
```

**On the production server** (in its own folder, never inside `~/cos`; low priority and capped
threads so the live app keeps its CPU). Check the load first and run outside working hours:

```bash
scp -r spikes/stt meeting.m4a reference.txt user@172.16.5.123:~/stt-spike/
ssh user@172.16.5.123
cd ~/stt-spike && uptime && nproc && free -g
python3 -m venv .venv && .venv/bin/pip install faster-whisper
nice -n 19 .venv/bin/python stt/bench_stt.py meeting.m4a --reference reference.txt \
  --models small medium large-v3-turbo --threads 4 --json results.json
```

Clean-up (removes everything the spike added): `rm -rf ~/stt-spike ~/.cache/huggingface`.

Models download from Hugging Face on first use: small ≈ 0.5 GB, medium ≈ 1.5 GB,
large-v3-turbo ≈ 1.6 GB.

## 2. Capture probes — `capture/`

| OS | Command | Writes |
|---|---|---|
| macOS 13+ | `swift spikes/capture/capture_macos.swift 20` | `system-audio.caf`, `microphone.caf` |
| Windows 10/11 | see the docstring in `capture_windows.py` | `system-audio.wav`, `microphone.wav` |

During the 20 seconds, play a video or join a test Teams/Zoom call and speak. macOS asks for
Screen Recording and Microphone permission for Terminal on the first run; grant both, restart
Terminal, run again. Send back the printed summary (and any error, verbatim).

**Call detection (auto-record, desktop 0.5.1)**, Windows and Linux:
`py -3 spikes\capture\probe_call_detection.py 120` (Windows) or
`python3 spikes/capture/probe_call_detection.py 120` (Linux). It runs the desktop app's own
detector every 2 s; join and leave a Teams/Zoom test call during the run and send back the
summary. No packages needed; it records nothing.

The macOS probe uses ScreenCaptureKit, the same API the desktop app will use; the Windows probe
uses WASAPI loopback. Linux (PipeWire/PulseAudio monitor source) is out of scope for the pilot.

## Results

Record outcomes in the master plan doc ("First build" section) and here:

| Date | Machine | Test | Result |
|---|---|---|---|
| 2026-12-08 | Production server (2 vCPU Xeon Gold 5317, 7 GB, no GPU), container capped at 1.5 CPU / 3 GB | STT speed on 8.7 min LibriSpeech (read speech) | small: 8.6 min per 60-min meeting, WER 6.7%, 1.0 GB (**pass**). large-v3-turbo: 33.1 min, WER 3.5%, 2.2 GB (too slow). medium: killed by the 3 GB cap. Live app stayed at HTTP 200, ≤ 10.6 ms. [results](stt/results/2026-12-08-server.json) |
| | Mac | Capture probe | not run yet |
| | Windows PC | Capture probe | not run yet |
| 2026-12-09 | Dev laptop (Kali, PipeWire, no `pactl`) | Call-detection probe | first run: detector unavailable (no `pactl`); added the `pw-dump` fallback; now sees capture streams (`pw-record` test) |
| | Windows PC | Call-detection probe (Teams, Zoom) | not run yet |
| 2026-12-15 | Dev laptop (Linux) + production server | Coding agent spike (SDK in the sidecar, gateway, evals, load) | **pass** on Linux: engine as a separate file keeps the runtime at 119 MB and 2.0 s start; caching, token refresh and metering work through the gateway; 11/11 seeded bugs fixed for $2.26; 100 concurrent streams with the live app unaffected. Details: [`coding/README.md`](coding/README.md) |
| | Mac, Windows PC | Coding agent: `coding/build_probe.py` | not run yet |
| | | STT accuracy on a real, consented meeting recording | not run yet: production has no recordings so far (15 Dec). Tool ready: [`stt/accuracy_real.py`](stt/accuracy_real.py) (word error rate and right-speaker share of what production stored; steps in its docstring) |

Note: `make_librispeech_sample.py` builds the public test set from the Hugging Face dataset
`hf-internal-testing/librispeech_asr_dummy`. `bench_stt.py` reads 16 kHz mono WAV files itself,
because faster-whisper's own decoder fails with PyAV 16 (`unexpected keyword argument
'metadata_errors'`); other formats still go through faster-whisper.
