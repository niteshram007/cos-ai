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
   - **macOS 13+**: the bundled helper `cos-audio-mac` (`apps/desktop/mac-audio/main.swift`):
     ScreenCaptureKit for the Mac's sound, AVAudioEngine for the microphone, streamed to the
     runtime in the same 16 kHz two-channel format (`cos_runtime/macaudio.py`). The first
     recording asks for **Microphone** and **Screen & System Audio Recording** permission; after
     granting the second, quit and reopen the app. **Written on Linux and not yet compiled or
     run on a Mac**: the first Mac build is its first test (see "Mac check" below).
2. **Server API** (`backend/app/api/v1/recordings.py`):
   - Device (bearer token): `POST /api/v1/devices/recordings`,
     `PUT …/{id}/chunks/{seq}`, `POST …/{id}/complete`, `DELETE …/{id}`.
   - User (session): `GET /api/v1/recordings`, `GET …/{id}`, `GET …/{id}/audio`,
     `DELETE …/{id}`, `POST …/upload` (multipart, audio/* or video/*, up to 2 GB). The upload
     is parsed as it streams in and written straight into sealed 4 MB chunks: neither nginx
     (`proxy_request_buffering off`, `client_max_body_size 2100m`) nor the API (whose `/tmp` is
     a tmpfs, i.e. memory) spools it. Audio is streamed with HTTP Range support (seekable), one
     chunk decrypted at a time.
   - Chunks are sealed with the same envelope encryption as library documents, under
     `DOCUMENTS_DIR/recordings/<principal>/<recording>/`.
3. **Transcriber** (`transcriber` service, queue `transcribe`, `backend/app/recordings/`):
   faster-whisper `large-v3-turbo` (int8, 2 threads, beam 1) for desktop recordings, `small` for
   uploaded files (see "Transcription speed" below), hinted with the meeting's subject,
   organizer and attendee names so names and terms come out right. Each segment is labelled by comparing the two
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

## Auto-record (desktop 0.5.1)

The desktop app can start recording when a meeting starts. Each person chooses in
**Settings → Meetings → When a meeting starts**: *Do nothing*, *Ask me to record it* (the
default) or *Record it automatically*.

- **Signals** (`apps/desktop/runtime/cos_runtime/autorecord.py`, checked every 5 s):
  - the calendar: `GET /api/v1/devices/recordings/schedule` (every 5 minutes) lists the meetings
    of the next 4 hours with an action for each (`auto`, `ask` or `skip`), worked out on the
    server (`backend/app/recordings/autorecord.py`). Cancelled, declined, all-day and "free"
    entries are left out. A meeting counts from 10 minutes before its start;
  - the call: a meeting app (Teams, Zoom, Webex, Slack, …) using the microphone. A browser
    using the microphone counts only during a calendar meeting. Linux: `pactl list
    source-outputs`, or PipeWire's `pw-dump` where `pactl` isn't installed. Windows: the privacy settings' "using your microphone" registry entries
    (`CapabilityAccessManager\ConsentStore\microphone`; an entry "in use" for over 8 hours is
    treated as a crashed app's leftover). The app's own recorder is ignored. Nothing is polled
    while the mode is *Do nothing*.
- **Start**: once the call has been seen twice in a row (10 s), so a sound check doesn't
  count. *Auto* records and shows a notification plus the red banner. *Ask* shows a small
  "Record it?" window in the top-right corner (it goes away when the call ends or after 3
  minutes). A call that isn't on the calendar is only ever asked about.
- **Stop**: 30 s after the call app releases the microphone, for recordings auto-record
  started. One you started yourself is never stopped. If a recording runs 10 minutes past
  the meeting's end, a notification says so once. The tray also has **Discard recording**
  (it asks first).
- **One decision per call**: overlapping meetings take the most careful rule (skip, then ask,
  then auto), and a call keeps that decision until it ends, so the next meeting's window can't
  turn a declined or skipped call into a recording. A gap of less than 30 s is the same call.
- **Remembered**: "Not now", an unanswered question, or stopping a recording yourself means
  that meeting isn't offered again. If the call ends and you rejoin, a recording that stopped
  on its own starts again.
- **Held back to "ask"** even in *Auto* mode: meetings with external attendees (and attendees
  with no known address), invites you haven't accepted (no answer or tentative), and private
  entries.
- **Organisation limits** (`.env.prod`, see Settings below): `AUTO_RECORD_ALLOW_AUTO`,
  `AUTO_RECORD_EXTERNAL_ASK`, `AUTO_RECORD_SKIP_KEYWORDS`. Skip words match whole words
  ("HR" skips "HR sync", not "Three-way review"). People can add their own skip words.
- **Check a computer before release**: `spikes/capture/probe_call_detection.py` runs the same
  detector every 2 s and prints which programs use the microphone (records nothing).
- **macOS**: call detection needs macOS 14+ (Core Audio's per-process input state, through
  `cos-audio-mac mic-users`); on macOS 13 recording works but auto-record can't tell when a
  call starts.
- **Not yet verified**: microphone detection on a real Windows PC with Teams and Zoom (new Teams
  is a packaged app, listed as `MSTeams_8wekyb3d8bbwe`), and everything on macOS.

### Mac check (first macOS build)

After `scripts/build_desktop.sh` on the Mac (it compiles the helper; a compile error stops the
build: send it back verbatim):

```bash
"apps/desktop/src-tauri/target/release/bundle/macos/Chief of Staff.app/Contents/MacOS/cos-audio-mac" check
```

It prints the macOS version, both permissions and the apps using a microphone. Then install the
app, record a 1-minute test call from the tray, and check the meeting page has both voices
("You" and the others). If your own voice is missing, the helper was signed without the
`com.apple.security.device.audio-input` entitlement (the build prints a warning).

## Transcription speed (2026-12-18)

Goal: a transcript within ~10 minutes. Measured on this server
(`spikes/stt/results/2026-12-08-server.json`): `large-v3-turbo` ≈ 33 min per hour of audio
(~0.55× real time, peak ~2.2 GB), `small` ≈ 9 min per hour.

- **Desktop recordings are transcribed while they are recorded.** Every chunk upload that
  completes another `STT_LIVE_WINDOW_SECONDS` (240 s) of audio queues
  `recordings.transcribe_live` on the `transcribe` queue. The job transcribes every complete
  window there is, one after the other, with `large-v3-turbo`:
  - a window ends at the quietest 200 ms of its last `STT_LIVE_CUT_SEARCH_SECONDS` (10 s), so
    no word is cut in two; segment times are stored relative to the recording's start;
  - each window's prompt is the meeting prompt plus the end of the previous window's text
    (Whisper's "previous text" across windows; off with `STT_CONTEXT_PROMPT=false`);
  - each window is a row in `recording_windows` (migration `0023`): (recording, start frame,
    end frame, segments, model). Windows tile the audio from 0 without gaps. Only chunks
    uploaded without a gap from chunk 0 count;
  - one job per recording at a time: a Postgres advisory lock on its own connection (released
    by Postgres if the worker dies, so it can't go stale). A second job finds it busy and
    stops; a window is only stored while the recording is `recording` or `uploaded`, under the
    row lock.
- **On complete** (`recordings.transcribe`): the job waits up to 10 minutes for a window in
  progress, claims the recording, then transcribes only the audio after the last window, merges,
  labels speakers on the full two-channel audio as before, and runs the same post-processing
  (transcript item, meeting link, digest, commitments). The windows are deleted in the same
  transaction that stores the transcript. A 1-hour meeting leaves ≤ ~4-5 minutes of tail: the
  transcript is ready ~2-5 minutes after it ends (it was ~35).
- **Fallback**: windows that don't tile the audio (a gap, past the end, unreadable) are
  ignored and the whole recording is transcribed as before (logged as "the partial transcript
  doesn't fit the audio"). A worker that dies mid-window loses only that window: the next live
  job or the final one redoes it. Live jobs are not acknowledged late and never retried.
- **Discard/delete** (desktop or web) and the audio purge delete the windows too.
- **Uploads use `STT_UPLOAD_MODEL`** (`small`): 1 hour of audio ≈ 9 minutes. The transcriber
  keeps one model in memory at a time (3 GB cap): switching (an upload after a meeting window)
  unloads one and loads the other, a few seconds. The worker runs one task at a time
  (`--concurrency 1`), so a live window and an upload never hold models together. The worker
  process is replaced every 100 tasks (was 20: live windows are many small tasks).
- **Uploads are decoded from disk**: the sealed chunks are decrypted one at a time into a
  private temporary file under `DOCUMENTS_DIR/.tmp/` (the documents volume, not `/tmp`, which
  is a tmpfs counted against memory), opened with PyAV, and only the first audio track is
  decoded (video frames are never decoded), stopping at `RECORDING_MAX_SECONDS`. The file is
  deleted right after decoding; leftovers of a crashed worker are removed after 6 hours.
- **Compact copy**: after an upload is transcribed, its stored original (often a video) is
  replaced by 16 kHz mono AAC in MP4 (`audio/mp4`, ~14 MB per hour), or FLAC (`audio/flac`,
  ~55 MB per hour) if AAC can't be encoded, and the original chunks are deleted. If encoding
  or storing fails the original is kept ("kept the original upload" in the transcriber log).
  For a file longer than `RECORDING_MAX_SECONDS` only the transcribed part is kept.
- **CPU during meetings**: the transcriber (capped at 1.5 CPUs) is now busy about half of
  every meeting instead of after it. If it falls behind (e.g. several people recording at
  once, or a long upload running), the windows catch up later and the final tail is longer;
  nothing breaks. More than ~2 simultaneous recordings on this server need a separate
  transcription VM or a GPU.

## Settings (`.env.prod`)

| Setting | Default | Meaning |
|---|---|---|
| `RECORDINGS_ENABLED` | `true` | Off: new recordings and uploads are refused (409). |
| `STT_MODEL` | `large-v3-turbo` | faster-whisper model for desktop recordings (~33 min per audio hour on 2 vCPUs, ~2.2 GB peak). `small` is ~4× faster and less accurate. |
| `STT_UPLOAD_MODEL` | `small` | Model for uploaded files (~9 min per audio hour). Empty = `STT_MODEL`. |
| `STT_LIVE` | `true` | Transcribe desktop recordings while they are recorded. `false`: everything after the recording ends, as before. |
| `STT_LIVE_WINDOW_SECONDS` | `240` | Audio per live window (30-1200). |
| `STT_LIVE_CUT_SEARCH_SECONDS` | `10` | A window ends at the quietest moment of its last this-many seconds. |
| `STT_BEAM_SIZE` | `1` | Beam search width; higher is slower. |
| `STT_CONTEXT_PROMPT` | `true` | Pass the meeting subject and attendee names to the transcriber as hints, plus the end of the previous window's text to each window. |
| `STT_THREADS` | `2` | CPU threads for one transcription. |
| `STT_LANGUAGE` | (detect) | e.g. `en` to skip language detection. |
| `RECORDING_AUDIO_RETENTION_WORKING_DAYS` | `3` | Raw audio is deleted this many working days (Mon–Fri, the person's timezone; public holidays count as working days) after the recording ended, once it is no longer being transcribed. Transcripts and notes stay. Checked hourly. |
| `RECORDING_AUDIO_RETENTION_DAYS` | `7` | Backstop: any audio older than this many calendar days is deleted whatever its state (`0` = no backstop). |
| `RECORDING_MAX_SECONDS` | `14400` | Longest recording (4 h), and how much of an uploaded file is transcribed. |
| `AUTO_RECORD_ALLOW_AUTO` | `true` | `false`: people can choose only *Ask* or *Do nothing*; an earlier *Auto* choice acts (and shows in Settings) as *Ask*. |
| `AUTO_RECORD_EXTERNAL_ASK` | `true` | Always ask first when anyone outside `INTERNAL_DOMAINS` (or the person's own domain) is invited. |
| `AUTO_RECORD_SKIP_KEYWORDS` | (none) | Comma-separated whole words; meetings whose title contains one are never offered (e.g. `1:1,HR,interview`). |
| `TRANSCRIPTS_ENABLED` | `true` | Pick up Teams' own transcripts of meetings the person organised or was invited to, with no app open (checked every 15 minutes for 7 days after a meeting). Needs Graph access to transcripts allowed for the tenant; see "Meetings missed when no app is open" below. |
| `WEB_IDLE_SIGN_OUT` | `false` | `true`: the browser workspace signs people out after `SESSION_IDLE_MINUTES` without activity, as before 2026-12-23. Admin console and desktop sessions always do; every session ends `SESSION_TTL_HOURS` (12) after sign-in. |

## Privacy and consent

- The banner, the notification at start and the Home card all tell the user to announce the
  recording. An automatic notice in the meeting chat is a later step (it needs the Teams post
  action and an approval).
- Auto-record: the other people on a call can't see a recorder, so *Ask* is the default,
  meetings with external attendees are asked about even in *Auto* mode, and calls that aren't
  on the calendar are never recorded without asking. Settings warns about this when *Auto* is
  chosen. Check the policy with legal/HR before allowing *Auto* (India's DPDP Act expects
  notice; some places require everyone's consent).
- Recordings are private to the person who made them. Other users, other devices and other
  principals get 404.
- The audit log records start, upload, transcription, audio playback and deletion.
- Raw audio: encrypted at rest, deleted 3 working days after the meeting (`RECORDING_AUDIO_RETENTION_WORKING_DAYS`), at most 7 days (`RECORDING_AUDIO_RETENTION_DAYS`).
- Update the DPIA (`docs/dpia-template.md`) for audio processing before the pilot.

## Deploy

1. Back up first: `scripts/deploy.sh backup`.
2. `scripts/deploy.sh push`. It builds the new `transcriber` image, runs migration
   `0013_recordings` (one new table, no change to existing ones), and starts the service.
   **Note:** production currently runs images built from 67ce412 plus uncommitted changes, so
   this deploy also ships everything committed since (the vulnerability patch, the desktop
   0.5.1 changes). Test the full set first.
3. The first transcription downloads the model into the `stt-models` volume (`large-v3-turbo`
   ~1.6 GB; `small`, used for voice clips, ~0.5 GB).
4. Check: `scripts/deploy.sh status` shows `transcriber` running. Upload a short audio file
   under Meetings, and it appears under Past meetings with a transcript within a few minutes.
5. Desktop: the record button needs desktop **0.5.1** (rebuild and publish per
   `desktop-build-macos-windows.md`).

### Deploy: faster transcripts (2026-12-18)

Migration `0023_recording_windows` (one new table, nothing else changes). Ship the backend,
transcriber, worker and nginx together (`client_max_body_size 2100m`). Recordings in progress
during the deploy simply have no windows for the time before it and are transcribed in full
(or from the first window the new transcriber makes). Check after deploy:

- record a 10-minute test meeting from the desktop app; during it, `recordings.transcribe_live`
  lines appear in the transcriber log about every 4 minutes; the transcript shows up within
  ~3 minutes of stopping;
- upload a video of a few minutes under Meetings: the transcript arrives in about a sixth of
  its length, and the recording's audio then plays as `audio/mp4` (or `audio/flac`).

Rollback: `STT_LIVE=false` (and `STT_UPLOAD_MODEL=` for the accurate model on uploads), then
restart `api` and `transcriber`. The table is harmless to old code; `alembic downgrade 0022`
drops it. Old code can still play compacted uploads (it serves `media_type`).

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
  transcript fetcher on recorded meetings) and `backend/tests/test_recordings_live.py` (live
  windows give the same transcript as a full run on synthetic audio, quiet cut points, missing
  or inconsistent windows fall back, the lock, discard clears windows, the upload model and
  one-model-at-a-time, 2 GB streamed uploads decoded from disk, the compact copy). The PyAV
  decode/encode test runs only where `av` is installed (the transcriber image), not in the
  test venv.
- Desktop runtime: `apps/desktop/runtime/tests/test_recorder.py` (11 tests, including resume
  after a crash, refused uploads set aside, and capture failure).
- Auto-record: `backend/tests/test_auto_record.py` (schedule actions, organisation limits) and
  `apps/desktop/runtime/tests/test_autorecord.py` (start, ask, stop after the call, rejoin,
  declines remembered, browser and unscheduled calls, `pactl` parsing).
- On a machine without Python, Node or Rust: `scripts/ci_on_server.sh`
  (`--runtime`, `--ui`) runs them in capped, throwaway containers on the server.

## Deployed: browser access, browser recording, live transcripts (2026-12-18, 07:57 UTC)

- Release `20261218-075743-0185087` (before: `20261218-045659-541947e`), migration `0022 → 0023`
  (`recording_windows`). Backup first: `~/cos/shared/predeploy-20261218c/cos-20261218T075723Z.dump` (checksum checked)
  with both release manifests, `previous-version.txt` and a copy of `.env.prod` (`env.prod.bak`, mode 600).
- **Configuration change:** `DESKTOP_ONLY_MEMBERS=true → false` in `~/cos/shared/.env.prod` (the owner asked for
  browser access because the desktop installers aren't signed yet). Members can now use the whole app in a browser;
  sign-in is still limited to people on Admin → People. To undo: set it back to `true` and `docker compose up -d`.
- Included: the browser recorder (`/api/v1/recordings/live`, origin `browser`), live transcription while recording,
  `STT_UPLOAD_MODEL=small` for uploads, 2 GB uploads with a compact audio copy, admins' full workspace in a browser,
  AI settings without the confirm step, AI model at person creation, `reasoning_effort: none` for model endpoints.
- Checked after: all 10 services up (healthchecks healthy), no errors in api/worker/transcriber/web/nginx, `/healthz`,
  `/login`, `/app`, `/app/meetings`, `/app/admin`, `/recorder-worklet.js` 200; Permissions-Policy has
  `display-capture=(self)`; new routes answer 401 without a session; `recordings.transcribe_live` registered in the
  transcriber; compact copy encodes AAC in the transcriber image (PyAV 19.1.0).
- Tests: backend 421 passed (+ the PyAV test with PyAV 19.1.0), web lint/types/build clean. Not yet tried: real
  microphone/tab capture in Chrome/Edge on a Mac or Windows PC, and a real 2 GB upload through nginx.
- Rollback: `scripts/deploy.sh rollback` (migration 0023 only adds a table; the previous release ignores it), and
  restore `DESKTOP_ONLY_MEMBERS` from `env.prod.bak` if wanted.

## Calls recorded in the browser (since 2026-12-18)

A browser can't see calls on the computer, so the open Chief of Staff tab asks
`GET /api/v1/recordings/live/call-status` every 15 s. The server reads the person's Teams presence
(application permission **`Presence.Read.All`**, app token, cached 10 s per person) and answers
`in_call` for the activities `InACall`, `InAConferenceCall`, `Presenting` (a calendar "In a meeting"
alone is not a call).

- The person's "When a meeting or call starts" setting decides: **Record automatically** → recording
  starts with the microphone the moment the call starts, and stops and is transcribed 30 s after Teams
  shows the call ended; **Ask me** → a banner and notification offer "Record"; **Do nothing** → Teams
  isn't asked. The organisation's `AUTO_RECORD_ALLOW_AUTO=false` turns "automatically" into "ask".
- Automatic start needs the microphone already allowed for the site (first time: click Record and
  choose "Allow while visiting the site"). Until then the banner asks instead.
- The call's own sound (other people, speaker names) needs a click: **Add call sound** in the recorder
  bar shares the call's tab, or the whole screen with system audio (Windows). Until then only the
  microphone is recorded.
- A Chief of Staff tab must be open (it may be in the background; Chrome may then check only once a
  minute).

**Setup (tenant admin, once):** Entra admin center → App registrations → the Chief of Staff app → API
permissions → Add → Microsoft Graph → Application permissions → `Presence.Read.All` → **Grant admin
consent**. Before that, `call-status` answers `{"available": false, "reason": "permission_missing"}`
(re-checked every 5 minutes) and nothing else changes.

## Uploads: which meeting they belong to (since 2026-12-18)

Before: an upload with no start time was stamped with the upload time and attached to whatever
calendar meeting was going on then (Michael's two Teams call recordings, uploaded during
"Chief of Staff Logistical Coordination.", landed in that meeting). Now:

- A Teams (`…-YYYYMMDD_HHMMSS-Meeting Recording`) or Zoom (`GMTYYYYMMDD-HHMMSS…`) file name gives
  the start time (UTC), and the recording is matched to the calendar meeting at that time, or gets
  its own entry under its title.
- An upload of unknown time (stamped within 2 minutes of its creation) is never matched to a
  calendar meeting: it gets its own entry, dated at the upload.
- After uploading, the Meetings page says the date and name to look for and jumps there.
- **Deployed 2026-12-18, 09:28 UTC:** release `20261218-092840-ca0aa20` (before: `20261218-083930-1adb140`),
  no migration. Backup first: `~/cos/shared/predeploy-20261218e/cos-20261218T092829Z.dump` (checksum
  checked) with manifests, `previous-version.txt` and `env.prod.bak`; no recording was in progress.
  Checked after: all services up, no errors, file-name dating works, `call-status` answers
  `permission_missing` until `Presence.Read.All` is granted. Rollback: `scripts/deploy.sh rollback`.
- **Repair 2026-12-18, 09:40 UTC (approved by the admin):** Michael Sanchez's two uploads moved to their own
  entries with `scripts/repairs/2026-12-18-refile-uploads.py` (dry run first, then `--apply`):
  "Call with Sonu Nair…" → 18 Dec 01:04 UTC (was in "Chief of Staff Logistical Coordination."),
  "Call with Chang…" → 16 Dec 04:46 UTC (was in "Introduction"). The two calendar meetings went back to
  no transcript ("pending"); transcripts re-indexed for search; audited as `recording.refiled`. Nothing
  else had been derived from them (no action items, decisions, shares or summaries). Rows before the
  change: `~/cos/shared/predeploy-20261218e/refile-michael-rows.sql.json` (plus that folder's full dump).

## Accurate second transcription for uploads (2026-12-18)

- An upload is first transcribed with the fast model (`STT_UPLOAD_MODEL`, "small": a 1-hour file in
  ~10 min), so a transcript and notes appear quickly. With `STT_UPLOAD_REFINE=true` (default) the
  stored audio is then transcribed again with the accurate model (`STT_MODEL`, large-v3-turbo).
- It runs in 10-minute pieces (`recordings.refine` on the transcribe queue, ~7 min each on the
  transcriber's 1.5 CPUs; about 45 min per audio hour). Each piece is kept in `recording_windows`
  and the next piece goes to the back of the queue, so live calls and new uploads wait at most one
  piece. When all pieces are done the transcript is replaced (same item), which queues new notes;
  the meeting page says "Quick transcript…" until then. Audit: `recording.refined`.
- State is in the transcript item's `extra.stt_refine`: `pending`, `done`, or `failed` (the quick
  transcript stays). `extra.stt_model` names the model that made the current text.
- `recordings.sweep` (every 10 min) restarts a pass that went quiet for an hour (worker died, a
  piece failed), up to 3 times, for uploads from the last 7 days. Deleting the recording or its audio
  stops the pass.
- Memory: the piece's audio is cut out and the decoded file freed before the model runs (a 4-hour
  file decodes to ~0.9 GB; the model needs ~2.2 GB of the transcriber's 3 GB).
- Uploads transcribed before this change have no `stt_refine` and are left as they are.

## Calls in the browser need Presence.Read.All

Automatic call recording in the browser reads Teams presence. Without the `Presence.Read.All`
application permission (admin consent in Entra), `/recordings/live/call-status` answers
`permission_missing` and nothing starts; Settings shows a note saying so.
- **Deployed 2026-12-18, 11:03 UTC:** release `20261218-110249-57c677f` (before: `20261218-101331-8d6ac0b`),
  no migration. Backup: `~/cos/shared/predeploy-20261218h/cos-20261218T110240Z.dump` (checksum checked). Checked
  after: all services up with no errors; the transcriber registered `recordings.refine`; settings
  `DIGEST_EFFORT=high`, `STT_UPLOAD_REFINE=true`; `/agent/usage` returns the breakdown; the web bundle has the
  AI spend panel and the quick-transcript label. Existing meetings and uploads were not changed.
- **Existing meetings redone 2026-12-18 11:27–11:57 UTC (admin approved):** row backup
  `~/cos/shared/predeploy-20261218h/redo-meetings-rows.json` (3 meetings, 3 transcripts, 9 action items, 2 decisions).
  Michael's two uploads were marked `stt_refine=pending` (audit `recording.refine_requested`) and given the accurate
  pass: "Call with Sonu Nair" (17 min, 2 pieces) and "Call with Chang" (32 min, 4 pieces), ~5.7 min per 10-min
  piece, transcriber peak 2.3 of 3 GB, no restarts; then new notes (9 topics/48 points and 15 topics/73 points).
  Nitesh's desktop call (already large-v3-turbo) got new notes only (7 topics/24 points); its 2 edited and 2 closed
  action items were kept. Notes cost $0.43 in total. No webhooks configured, so nothing was sent out. To undo, restore
  `meetings.digest` and the transcript `body_text`/`extra` from the backup file.

## Meetings missed when no app is open (2026-12-23)

**Reported:** meetings were recorded only while Chief of Staff was open, so most were missed. In
the 14 days to 2026-12-23, 1 of 29 Teams meetings in production had a transcript.

**Causes (checked in production):**
- Recording happens in a client: the desktop app (it records calls while running; closing the
  window keeps it in the tray, but "Start Chief of Staff when I log in" is off by default, so after
  a restart it isn't running until someone opens it) or a signed-in browser tab (it records when
  Teams shows the person in a call; Teams presence works, delegated `Presence.Read.All`).
- The browser workspace signed people out after 30 minutes without mouse or keyboard activity,
  which is exactly what happens during a call, so the tab stopped recording.
- The server-side route, Teams' own transcripts, was off (`TRANSCRIPTS_ENABLED=false`), and
  Microsoft refuses it anyway: every lookup (as organiser or invitee, `/me` or `/users/{id}`)
  answers 403 "Graph API access to transcripts is disabled for this tenant". That is a Microsoft
  365 tenant setting; nothing on the request side gets around it. The delegated permission
  `OnlineMeetingTranscript.Read.All` itself is granted.

**Changed:**
- Browser workspace sessions no longer end for inactivity (`WEB_IDLE_SIGN_OUT=false`; `/auth/me`
  returns `idle_minutes: 0`, so the browser's idle timer doesn't run). An open tab stays signed in
  until the 12-hour session limit. Admin console sessions (password + authenticator) and desktop
  sessions still end after 30 idle minutes. People should lock their computer when they leave it.
- Teams transcripts are switched on (`TRANSCRIPTS_ENABLED=true`). While the tenant refuses, the
  first refusal stops the round, Settings → Connected data shows "Teams transcripts are turned off
  for your organisation's Microsoft 365…", meetings are left as they are, and Microsoft is asked
  again every 6 hours. Once the tenant allows it, transcripts of meetings that were transcribed in
  Teams (up to 7 days back) arrive with no deploy, and get notes, decisions and actions like a
  recording.

**For Mindteck IT (Teams administrators), to have meetings captured with no app open:**
1. Allow Graph API access to meeting transcripts for the tenant (it currently answers
   "disabled for this tenant").
2. Keep transcription allowed in the Teams meeting policy (`AllowTranscription`), for organisers
   and for the people who start it.
3. Optionally let organisers have meetings transcribed automatically: the meeting policy's
   `AutoRecording` setting shows "Record and transcribe automatically" in meeting options (off by
   default for meetings). Microsoft's auto-recording page says that setting doesn't cover
   transcripts, so check after turning it on that an automatically recorded meeting also has a
   transcript.
A Teams transcript exists only when someone transcribed the meeting; the server can't record
audio itself.

**Also found after the first deploy:** one member's calendar had not synced since 2026-12-21 15:49
UTC: an attendee's name was longer than `people.display_name` (256 characters), so every round
failed (`StringDataRightTruncationError`, retried every 30 minutes) and none of their newer meetings
could be offered for recording. Names are now cut to 256 characters and addresses over 320
characters (not real addresses) are left out instead of failing the round
(`app/intelligence/entities.py`); the next round catches up by itself.

**Deployed 2026-12-23:**
- 02:56 UTC, release `20261223-025556-ef988f5` (before: `20261221-144007-1cd2c3a`), no migration.
  Backup `cos-20261223T025550Z.dump` (checksum checked) and `.env.prod` copied first; the only
  setting changed was `TRANSCRIPTS_ENABLED` `'false'` → `'true'`. Checked after: all services
  healthy; browser workspace sessions end after 720 idle minutes (the 12-hour limit), admin console
  and desktop after 30; the transcript sync ran and recorded the tenant notice; audit chain intact.
- 03:12 UTC, release `20261223-031227-d872478` (the calendar fix), no migration. Backup
  `cos-20261223T031223Z.dump` first. The stuck calendar caught up at once (261 events, no
  calendar sync failing); no errors after the new worker started (03:14:27).
- The pre-deploy copies were removed after these checks; the hourly backups keep 14 days.
- **Rollback:** `scripts/deploy.sh rollback` (code), and set `TRANSCRIPTS_ENABLED='false'` in
  `~/cos/shared/.env.prod` to stop asking Microsoft for transcripts. `WEB_IDLE_SIGN_OUT=true`
  restores the browser's 30-minute idle sign-out without a code change.

**Not changed:** the desktop app's "Start Chief of Staff when I log in" default (needs a desktop
release); auto-record rules (meetings not yet accepted, private ones and ones with outside guests
are still asked about first).
