# Today page (start page) — 2026-12-21

## What changed

- **Today is the start page** at `/app`. It shows the brief, the schedule (next meeting, meeting overlaps, Join buttons), emails waiting for a reply or marked important, commitments due in the next 7 days, and the inbox. The headline comes from `GET /api/v1/chat/home`, which makes no AI call.
- **It stays live without a reload:**
  - It refreshes within about 2 seconds of a `today.changed` live event (sent by the worker when a sync brings in new items) or a `brief_ready` notification.
  - It also refreshes every 5 minutes and when the tab comes back into view.
  - If a refresh fails, the last data stays on screen and the status line says so.
- **The brief is rewritten every 4 hours** during the working day:
  - The rule is `is_brief_refresh_due` in `backend/app/intelligence/brief.py`: today's brief is at least 4 hours old, the brief time has passed, and it is before 20:00 local time.
  - The beat job `_daily_briefs` runs it, with the redis key `briefrefresh:{principal}` (4 h TTL) so it runs at most once per window.
  - The morning brief is the only one emailed.
  - Refreshes reuse the `briefctx:` cache, so an unchanged day costs no AI call.
- **Chat moved to `/app/chat`** and is now just the conversation. The brief, commitments, to-do and planner cards were removed from it. The `get_overview` and `update_todo` chat tools still work. Old `/app?c=…` and `/app?doc=…` links are forwarded, and notification links now point to `/app/chat?c=…`.
- **Devices page removed** (the app is used on the web). `/app/devices` redirects to `/app`, and the "No device is online" attention item is gone. Admins still see devices on the admin console Security page.
- **Sign-in refusals are now precise.** Previously every 403 at sign-in read "This account is suspended". A sign-in from the wrong address now says so and names the address (the server adds `sign in at <PUBLIC_BASE_URL>` to the refusal).
- **Sign-in from the wrong address forwards itself.**
  - On 2026-12-21, three admin password sign-ins (from 172.16.5.228 and 172.16.5.125) were refused with "cross-site sign-in refused". The login page wrongly showed that as "suspended".
  - Cause: the page was opened by an address other than `https://cos.mindteck.com`, most likely the server's IP. nginx answers on any name, but sign-in only accepts the app's address.
  - The account itself was active the whole time.
  - Fix: `GET /auth/methods?origin=…` reports whether that address may sign in, plus the app's address. The login page then forwards to `https://cos.mindteck.com/login`.
  - The origin check is unchanged and not loosened.
- **Microsoft permissions are read from the tokens** (`app/connectors/microsoft/permissions.py`). A permission granted with admin consent in Entra switches its feature on by itself. Nothing is added to `GRAPH_DELEGATED_SCOPES`, because requesting an ungranted permission would break every user's token refresh.
  - Admin console Overview has a new **Microsoft 365 permissions** panel (`GET /admin/graph-permissions`, cached 15 min, "Check again" refreshes).
  - At deploy time production had no application permissions, and delegated grants matching the request plus `Calendars.ReadWrite.Shared`, `ChatMessage.Read`, `OnlineMeetings.ReadWrite` and `People.Read.All`. Presence was not granted yet.
- **Presence.Read.All**:
  - The chat tool `check_availability` answers "is Ravi free?" from Teams presence (delegated). Until it is granted, the tool says that an admin needs to grant it.
  - Teams call detection now works with either the application grant or the person's own delegated token (`/me/presence`). A refused application token is not retried for 5 minutes.
- **Polish:** glyphs replaced with icons on the approval card, plainer labels, and the Today layout checked on a phone-sized screen.

## Files

- Web:
  - `apps/web/app/app/page.tsx` (Today)
  - `app/app/chat/page.tsx` (moved from `app/app/page.tsx`)
  - `app/app/today/page.tsx` and `app/app/devices/page.tsx` (redirects)
  - `components/Sidebar.tsx`, `AppShell.tsx`, `Workspace.tsx`, `TaskBar.tsx` and `chat.tsx`
  - `app/login/page.tsx`
  - the redirect pages for approvals, tasks and ask
  - `components/HomeCards.tsx` (deleted)
- Client: `packages/api-client/src/index.ts`:
  - adds the `today.changed` live event;
  - `chat()` no longer sends `cards`. The server still accepts `cards`, so older clients keep working.
- Backend:
  - `intelligence/brief.py`, `workers/tasks.py`, `agent/situation.py`
  - `taskengine/runner.py` and `mind/intentions.py` (links)
  - `api/v1/auth.py` (refusal text)
- Permissions and presence: `backend/app/connectors/microsoft/permissions.py`, `app/agent/people_tools.py` (new), `app/recordings/presence.py`, `api/v1/admin_console.py`, `api/v1/recordings.py`, `api/v1/chat.py`, `apps/web/app/app/admin/page.tsx`, `scripts/setup-entra-app.sh`.
- Tests: `backend/tests/test_graph_permissions.py` (new), `tests/test_recordings_presence.py`, `backend/tests/test_today.py` (new), `tests/test_promises.py` (link), `tests/test_agent_presence.py` (no device item).
- Docs: `docs/graph-permissions.md` section 7 (permissions for future tools).

No database migration and no configuration change.

## Rollback

Run `scripts/deploy.sh rollback`, which restores the previous release from `~/cos/app.prev`. Nothing in the database depends on this release.

## Deploy record: 2026-12-21

- **Release:** `20261221-130748-0a757fd`. The previous release, `20261221-100525-7aecece`, is kept in `~/cos/app.prev` for rollback.
- **Backup:** `cos-20261221T130735Z.dump` (3.1 MB, sha256 checked) taken before the deploy; it stays in the backups volume. The predeploy folder was removed after verification.
- **Checks after the deploy:**
  - All containers healthy, `/healthz` ok, migration still `0024`, and no errors in the logs.
  - `/`, `/app`, `/app/chat`, `/login` and `/app/admin` return 200.
  - `/auth/methods` refuses origin `https://172.16.5.123` and points to `https://cos.mindteck.com`; it allows the app's own address.
- **Permissions read in production:** no application permissions. Delegated: everything in use, plus `OnlineMeetings.ReadWrite`. Not granted yet: `Presence.Read.All` (both kinds) and the other planned permissions.
- **Disk:** 35% used.
