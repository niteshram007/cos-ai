# Runbook: meeting recordings (master plan phase 1)

The desktop app records a meeting (any app: Teams, Zoom, Meet, a phone softphone) without a bot
joining the call, and the server turns it into a transcript, digest, decisions and commitments.
People can also upload an audio or video file. Audio is transcribed **on this server**; it is
never sent to a third party. Only the redacted transcript text goes to the LLM, as before.

## How it works

1. **Desktop** (`apps/desktop/runtime/cos_runtime/recorder.py`): **Record meeting** on Home or
   in the tray. It captures the microphone (channel 0, the user) and the computer's sound
   (channel 1, everyone else) at 16 kHz. Every 30 s a chunk is written to an encrypted spool
   (`<app data>/recordings/`, AES-GCM with the device key) and uploaded in order. Uploads retry
   with backoff, and an unfinished upload resumes the next time the app starts. A red banner
   shows while recording.
   - Windows: WASAPI loopback. Linux: PulseAudio/PipeWire monitor (`soundcard` library).
   - **macOS: not yet.** It needs a ScreenCaptureKit helper, which is built after the
     capture probe passes (`spikes/capture/capture_macos.swift`). Until then the Mac app says
     recording isn't available.
2. **Server API** (`backend/app/api/v1/recordings.py`):
   - Device (bearer token): `POST /api/v1/devices/recordings`,
     `PUT …/{id}/chunks/{seq}`, `POST …/{id}/complete`, `DELETE …/{id}`.
   - User (session): `GET /api/v1/recordings`, `GET …/{id}`, `GET …/{id}/audio`,
     `DELETE …/{id}`, `POST …/upload` (multipart, audio/* or video/*, up to 200 MB). Audio is
     streamed with HTTP Range support (seekable), one chunk decrypted at a time.
   - Chunks are sealed with the same envelope encryption as library documents, under
     `DOCUMENTS_DIR/recordings/<principal>/<recording>/`.
3. **Transcriber** (`transcriber` service, queue `transcribe`, `backend/app/recordings/`):
   faster-whisper `small` (int8, 2 threads). Each segment is labelled by comparing the two
   channels: microphone-dominant means the user, otherwise "Other participants" (or the other
   attendee's name in a 1:1). The transcript becomes a `transcript` item linked to:
   - the calendar event it overlaps (at least 25 % of the recording, or 5 minutes), so the
     existing digest, commitments and search run unchanged; or
   - a new `adhoc_meeting` item for an unscheduled conversation, listed under Meetings with a
     **Recorded** badge.
4. **Web**: a meeting page shows each recording with a player and the full transcript.
   Clicking a timestamp plays from there. **Delete recording** removes the audio, the
   transcript, the commitments taken from it and the digest (which is rebuilt from any other
   transcript). Meetings has **Upload a recording**.

Capacity on the current server (2 vCPU, no GPU): about 9 minutes of CPU per hour of audio,
one recording at a time. That's fine for a ~5-person pilot. A 20-person pilot needs a separate
transcription VM or a GPU (see the master plan's spike results).

## Settings (`.env.prod`)

| Setting | Default | Meaning |
|---|---|---|
| `RECORDINGS_ENABLED` | `true` | Off: new recordings and uploads are refused (409). |
| `STT_MODEL` | `small` | faster-whisper model; `large-v3-turbo` is more accurate but ~4× slower on CPU. |
| `STT_THREADS` | `2` | CPU threads for one transcription. |
| `STT_LANGUAGE` | (detect) | e.g. `en` to skip language detection. |
| `RECORDING_AUDIO_RETENTION_DAYS` | `30` | Raw audio is deleted after this; transcripts stay (`0` = keep). |
| `RECORDING_MAX_SECONDS` | `14400` | Longest recording (4 h). |

## Privacy and consent

- The banner, the notification at start and the Home card all tell the user to announce the
  recording. An automatic notice in the meeting chat is a later step (it needs the Teams post
  action and an approval).
- Recordings are private to the person who made them. Other users, other devices and other
  principals get 404.
- The audit log records start, upload, transcription, audio playback and deletion.
- Raw audio: encrypted at rest, deleted after `RECORDING_AUDIO_RETENTION_DAYS`.
- Update the DPIA (`docs/dpia-template.md`) for audio processing before the pilot.

## Deploy

1. Back up first: `scripts/deploy.sh backup`.
2. `scripts/deploy.sh push`. It builds the new `transcriber` image, runs migration
   `0013_recordings` (one new table, no change to existing ones), and starts the service.
   **Note:** production currently runs images built from 67ce412 plus uncommitted changes, so
   this deploy also ships everything committed since (the vulnerability patch, the desktop
   0.5.1 changes). Test the full set first.
3. The first transcription downloads the `small` model (~0.5 GB) into the `stt-models` volume.
4. Check: `scripts/deploy.sh status` shows `transcriber` running. Upload a short audio file
   under Meetings, and it appears under Past meetings with a transcript within a few minutes.
5. Desktop: the record button needs desktop **0.5.1** (rebuild and publish per
   `desktop-build-macos-windows.md`).

## Rollback

- Turn the feature off without a deploy: `RECORDINGS_ENABLED=false`, then restart `api`.
- Full rollback: `scripts/deploy.sh rollback` (previous code). The `recordings` table is
  harmless to old code. To remove it:
  `docker compose … run --rm migrate alembic downgrade 0012` (this deletes the recordings
  list; the sealed audio stays under `DOCUMENTS_DIR/recordings/` until deleted).
- Stop transcription only: `docker compose … stop transcriber`. Uploads queue in Redis and
  are picked up (or re-queued by `recordings.sweep`) when it starts again.

## Tests

- Backend: `backend/tests/test_recordings.py` (21 tests, including races between upload,
  transcription and deletion, duplicate task deliveries, HTTP Range playback, and the Teams
  transcript fetcher on recorded meetings).
- Desktop runtime: `apps/desktop/runtime/tests/test_recorder.py` (11 tests, including resume
  after a crash, refused uploads set aside, and capture failure).
- On a machine without Python, Node or Rust: `scripts/ci_on_server.sh`
  (`--runtime`, `--ui`) runs them in capped, throwaway containers on the server.
