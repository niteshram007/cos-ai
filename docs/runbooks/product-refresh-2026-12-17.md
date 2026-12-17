# Product refresh (2026-12-17)

Branch `feature/2026-12-17-product-refresh`, from `release/2026-12-16-entra-signin` (`4ada3ca`).
No database migration: production stays at Alembic revision `0020`.

## What changed

| Area | Change | Main files |
|---|---|---|
| Web, admins | A browser session of an admin opens an **admin console** only: People, Usage (tokens and estimated cost per person, today or this month), API access (every personal API token, with revoke; integrations). | `apps/web/components/AdminConsole.tsx`, `apps/web/app/app/admin/{usage,api}/`, `backend/app/api/v1/admin.py` (`GET /admin/usage`, `GET /admin/api-tokens`, `DELETE /admin/api-tokens/{id}`, audit `admin.api_token_revoked`) |
| Web, members | "Reports" and "Shared with me" removed from the sidebar; `/app/reports` redirects to Commitments, `/app/shared/*` to Meetings. Agent controls removed from Settings (this-computer card, auto-approval rules). The context panel is closed by default and shows only approvals waiting and Memory; no cost or model-tier figures for members. | `Sidebar.tsx`, `ContextPanel.tsx`, `AppShell.tsx`, `settings/page.tsx` |
| Desktop | Sign-in is Microsoft only (server address and computer name, then the browser). The "Agent controls" screen is gone; tray says "This computer", "Pause/Resume assistant". "Unpair" is now "Sign out" (same action: forgets the pairing on this computer). The stop shortcut stays as a safety switch. | `apps/desktop/ui/src/views/{pair,home,about,activity}.ts`, `main.ts`, `src-tauri/src/tray.rs` |
| Commitments | Two panes: list (Open/Done/All, I owe/Owed to me, sort, search, overdue count) and detail (edit, due date, done/dismiss/reopen, reminder, source, meeting link). `GET /commitments/{id}` added; list items gain additive fields. | `apps/web/app/app/commitments/page.tsx`, `backend/app/api/v1/intel.py` |
| Reports | Daily and weekly reports are no longer scheduled (`reports.due`, `reports.weekly_due` removed from beat). API and table kept. | `backend/app/workers/celery_app.py` |
| Meetings | Teams-style calendar (Day / Work week / Week), side panel and detail page; shared meetings shown in the same calendar; no audio player or download anywhere (transcript only). `GET /meetings?start&end`, `GET /shared?start&end` (old forms unchanged). | `apps/web/app/app/meetings/**`, `backend/app/api/v1/{meetings,shares}.py` |
| Transcription | `STT_MODEL` default `small` → `large-v3-turbo` (int8, beam 1) with the meeting subject and attendee names as hints. Voice clips stay on `small`. Transcription time limit 2 h → 3 h; catch-up 10 → 15 min; broker `visibility_timeout` 1 h → 4 h (a late-acknowledged task running longer than this would be handed out again and run twice). | `backend/app/core/config.py`, `backend/app/recordings/{stt,service}.py`, `backend/app/workers/{tasks,celery_app}.py` |
| Meeting audio | Deleted **3 working days** (Mon–Fri, the person's timezone) after the recording ended, once transcription is finished; any audio older than 7 calendar days is deleted whatever its state. Transcripts and notes stay. The purge runs hourly (was every 6 h, 30 days). New `RECORDING_AUDIO_RETENTION_WORKING_DAYS=3`; `RECORDING_AUDIO_RETENTION_DAYS` is now the 7-day backstop. | `backend/app/recordings/service.py` (`purge_old_audio`, `add_working_days`), `backend/app/core/config.py`, `backend/app/workers/celery_app.py` |
| Brand mark | A cosmic mark (planet, tilted orbit and moon in a deep-space tile) for the app icon, favicon and in-app logo. Master: `apps/desktop/src-tauri/icons/source.svg`; icon set regenerated with `npx tauri icon`. Desktop app 0.5.3. | `apps/desktop/src-tauri/icons/`, `apps/web/components/{BrandMark.ts,Orb.tsx}`, `apps/web/app/icon.svg`, `apps/desktop/ui/src/{brand.ts,dom.ts}` |
| Coding agent | Removed. It was never committed or deployed (migration `0021_code_sessions` never ran). The uncommitted work was archived to `~/.cache/cos-coding-agent-archive-20261217/` on the dev laptop (a patch for 19 edited files and a tarball of 22 new files, with checksums); the committed prototype `spikes/coding/` was deleted (still in history at `d7e3a6b`). | `spikes/` |
| Mind | Three short sections: Focus, Keeping in mind, open Promises. | `apps/web/app/app/mind/page.tsx` |
| Chat | Model picker (Auto, Opus 5.5, Sonnet 5.5, Haiku 5.5), remembered per browser; `GET /chat/models`; `model` on `POST /chat` (unknown → 422). Questions about people ("who is Karim") now go to the model with tools instead of the tool-less light model. A tool whose database query fails no longer breaks the conversation (each tool runs in a savepoint), and any unexpected error ends the stream with a readable message. | `backend/app/api/v1/chat.py`, `backend/app/agent/{router,runtime}.py`, `apps/web/app/app/page.tsx` |
| Look and feel | Navy and cool grey instead of violet; a plain "CS" monogram instead of the animated orb; smaller corner radii, no gradients or entrance animations; product name "Chief of Staff" everywhere it was "COS AI"; a short corporate landing page. | `apps/web/app/globals.css`, `components/Orb.tsx`, `apps/desktop/ui/src/styles.css` |

Android is unchanged in this release.

## At deploy

1. On the first hourly run after the deploy, existing recordings past 3 working days lose their
   audio (transcripts stay). Check the server's `.env` for `RECORDING_AUDIO_RETENTION_DAYS`: an
   old value such as 30 only widens the backstop; the 3-working-day rule still applies.
2. Check the server's `.env` for `STT_MODEL`: if it says `small`, the new default does not apply.
   Remove the line (or set `large-v3-turbo`) to get the accuracy improvement.
3. The first meeting transcription downloads `large-v3-turbo` (~1.6 GB) into the `stt-models`
   volume. Disk was at 85% on 2026-12-16: check `df -h` first.
4. Celery workers must restart to pick up the new `visibility_timeout` (`remote.sh up` does).
5. Rebuild and publish the desktop app (0.5.3): the sign-in screen, tray and look changed.

## Rollback

`scripts/deploy.sh rollback` to the previous release (no schema change, so no database step).
To keep the new code but return to the faster transcriber, set `STT_MODEL=small` and restart
the transcriber.

## Deployed

- **2026-12-17, 14:48 UTC:** release `20261217-144850-2c5ff36` (`main`). Before:
  `20261216-155505-6f49a44`; migration stays `0020`. Backup taken first and copied to
  `~/cos/shared/predeploy-20261217/` (`cos-20261217T144100Z.dump`, checksum checked), with both
  release manifests and `previous-version.txt`. The server `.env` sets no `STT_MODEL` or
  retention values, so the defaults apply (checked in the worker: `large-v3-turbo`, 3 working
  days, 7-day backstop, `visibility_timeout` 14400 s, purge hourly). Checked after: all 10
  services healthy, `/healthz` 200, login, admin console, favicon, download page and
  `/api/v1/auth/methods` through `https://cos.mindteck.com`, no errors in api, worker, beat,
  transcriber, nginx or web. One recording had audio (16 Dec); it is due on Monday 21 Dec.
  Tests on `2c5ff36`: backend 390 passed (1 known fixture-date failure deselected:
  `test_generate_brief_and_apis`), desktop runtime 170 passed, web lint, type checks and
  production build clean.
- **2026-12-17, 14:52 UTC:** published desktop **0.5.3** for Linux (`.deb` and AppImage, signed
  updates). macOS and Windows have no downloads yet; Android stays 0.1.1.
- Rollback: `scripts/deploy.sh rollback` (back to `6f49a44`). Desktop: copy `latest.json.bak` and
  `desktop-latest.json.bak` from `~/cos/shared/predeploy-20261217/` back to
  `~/cos/shared/releases/latest.json` and `releases/desktop/latest.json`.
- **2026-12-17:** published desktop **0.5.4** for Linux. It fixes "Sign in with Microsoft", which
  failed in the installed 0.5.2 and 0.5.3 apps with "path not allowed: /pair-browser": the
  shell's allowlist of runtime paths (`src-tauri/src/runtime.rs`) never had `/pair-browser` and
  `/pair-browser/cancel`. A shell test now checks every path `ui/src/api.ts` calls. Rollback:
  restore `latest.json.0.5.3.bak` and `desktop-latest.json.0.5.3.bak` from
  `~/cos/shared/predeploy-20261217/`.

### Second deploy, 2026-12-17, 15:47 UTC

- **Why:** every chat turn failed with "AI service error (400)". Anthropic's reply was "Your
  credit balance is too low to access the Anthropic API": the account needs credit (Console →
  Plans & Billing); no code fixes that. Also reported: calendar and commitments pages looked
  poor, meetings didn't record by themselves, no way to record from the workspace, files
  dropped into chat never arrived.
- **Changes** (`4bdb8fc`, `3eff65a`, `ff50606`): clear messages for AI-service errors (and the
  reason in the log); auto-record defaults to "auto" (external, private, tentative meetings and
  unscheduled calls still ask); Meetings calendar and Commitments redesign; Record meeting
  button (desktop app only, `/__desktop/record`); the desktop window lets the page receive
  dropped files. No database changes (still `0020`).
- **Release:** `20261217-154730-ff50606` (before: `20261217-144850-2c5ff36`). Backup first:
  `~/cos/shared/predeploy-20261217b/cos-20261217T154720Z.dump` (checksum checked), with both
  release manifests and `previous-version.txt`. Checked after: all services healthy, `/healthz`,
  login, meetings, commitments, admin and auth methods 200, no errors in any service, new
  defaults active in the API. Tests: backend 392 passed (1 known fixture-date failure
  deselected), desktop runtime 170, shell 9, web lint and production build clean.
- **Desktop 0.5.5** published for Linux (`.deb`, AppImage).
- **Rollback:** `scripts/deploy.sh rollback` (to `2c5ff36`); desktop: restore the two `.bak`
  manifests from `~/cos/shared/predeploy-20261217b/`.
