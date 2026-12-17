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
| Mind | Three short sections: Focus, Keeping in mind, open Promises. | `apps/web/app/app/mind/page.tsx` |
| Chat | Model picker (Auto, Opus 5.5, Sonnet 5.5, Haiku 5.5), remembered per browser; `GET /chat/models`; `model` on `POST /chat` (unknown → 422). Questions about people ("who is Karim") now go to the model with tools instead of the tool-less light model. A tool whose database query fails no longer breaks the conversation (each tool runs in a savepoint), and any unexpected error ends the stream with a readable message. | `backend/app/api/v1/chat.py`, `backend/app/agent/{router,runtime}.py`, `apps/web/app/app/page.tsx` |
| Look and feel | Navy and cool grey instead of violet; a plain "CS" monogram instead of the animated orb; smaller corner radii, no gradients or entrance animations; product name "Chief of Staff" everywhere it was "COS AI"; a short corporate landing page. | `apps/web/app/globals.css`, `components/Orb.tsx`, `apps/desktop/ui/src/styles.css` |

Android is unchanged in this release.

## At deploy

1. Check the server's `.env` for `STT_MODEL`: if it says `small`, the new default does not apply.
   Remove the line (or set `large-v3-turbo`) to get the accuracy improvement.
2. The first meeting transcription downloads `large-v3-turbo` (~1.6 GB) into the `stt-models`
   volume. Disk was at 85% on 2026-12-16: check `df -h` first.
3. Celery workers must restart to pick up the new `visibility_timeout` (`remote.sh up` does).
4. Rebuild and publish the desktop app: the sign-in screen, tray and look changed.

## Rollback

`scripts/deploy.sh rollback` to the previous release (no schema change, so no database step).
To keep the new code but return to the faster transcriber, set `STT_MODEL=small` and restart
the transcriber.
