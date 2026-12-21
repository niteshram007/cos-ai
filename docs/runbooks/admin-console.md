# Admin console (since 2026-12-21)

The admin sign-in (password + authenticator code) opens the console at `/app/admin`. Every change
needs a recent sign-in check ("Confirm it's you") and is written to the activity log. Admins see
access, spend and status, not the content of anyone's work (no meeting titles or transcripts).

Plan and decisions: `docs/ADMIN_CONSOLE_PLAN.md`. Code: `backend/app/api/v1/admin_console.py`,
`backend/app/agent/allowance.py`, `backend/app/agent/spend.py`, `backend/app/core/org_settings.py`,
`apps/web/app/app/admin/*`, `apps/web/components/admin/console.tsx`.

## Pages

| Page | What it does |
|---|---|
| Overview | People counts, AI spend this month (by day and kind) against last month to date, the organisation budget, who is near or at their limit, requests for more, AI model requests, health (transcription queue, failed recordings, accurate passes, Teams call detection, a live check of the organisation's Claude key), recent admin activity |
| People | As before, plus each person's limit bar, filters (invited, near the limit, asking for more), and a dialog per person: AI limit (organisation / personal / none, add for this month, answer a request) and Devices & sessions (revoke a device, sign out everywhere) |
| Usage | Any of the last 12 months: totals, per day, by kind (chat, meeting notes, reports, background), by model, per person with this month's limit; CSV export |
| AI models | Unchanged |
| Recordings | Recordings needing attention (failed, waiting, being transcribed, accurate pass running) or the latest 50; owner, status, length and error only. **Retry** re-queues a failed recording whose audio still exists |
| Activity | The audit log with filters (person, kind of action, dates), older pages, CSV export |
| Security | Per person: how they sign in, two-step verification, last sign-in, open sessions, devices; sign out everywhere |
| Settings | Organisation settings that used to need a server change (below) |
| API access | Unchanged |

## Monthly AI limits

- **What counts:** chat, reports and background work on the organisation's Claude key, per calendar
  month (UTC). Meeting notes, a person's own Claude key and model endpoints don't count.
- **Limit for a person** = their personal limit if set (`access_grants.ai_monthly_cap_usd`; `0` = no
  limit), else the organisation's (Settings → Monthly AI limit per person, falling back to
  `AI_MONTHLY_CAP_USD` in `.env.prod`), plus this month's top-ups (`ai_allowance_topups`).
- **Alerts** (worker job `admin.allowance_alert`, each sent once per month and limit): the person at 80%
  and 100%; every active admin at 100% and when someone asks for more.
- **Ask for more:** a member asks from AI spend in the side panel or Settings → AI model (one request at
  a time, `ai_allowance_requests`). An admin adds it for this month, makes it their monthly limit, or
  declines; the person is told either way.
- **Organisation budget:** Settings → Organisation AI budget a month (0 = off). The beat job
  `admin.budget_check` (every 30 minutes) tells every admin at 80% and at 100%, once each per month.
  Nothing is stopped.
- Spend shown to a person is cached for a minute (`allowance:{person}:{YYYYMM}`); a change in the console
  clears it at once.

## Organisation settings

Stored in `org_settings` (one row per changed setting; no row = the server's value from `.env.prod`).
Every process re-reads them at most every 30 seconds, so a change applies everywhere within a minute,
with no restart. "Use the server's value" deletes the row.

| Setting | Server variable |
|---|---|
| Monthly AI limit per person | `AI_MONTHLY_CAP_USD` |
| Organisation AI budget a month | `AI_ORG_BUDGET_USD` |
| Chat answers work questions only | `CHAT_WORK_ONLY` |
| Auto-record: allow automatic recording | `AUTO_RECORD_ALLOW_AUTO` |
| Auto-record: ask before recording external meetings | `AUTO_RECORD_EXTERNAL_ASK` |
| Never auto-record meetings titled with | `AUTO_RECORD_SKIP_KEYWORDS` |
| Keep recording audio (working days) | `RECORDING_AUDIO_RETENTION_WORKING_DAYS` |
| Accurate second transcription of uploads | `STT_UPLOAD_REFINE` |

## Database (migration 0024, additive)

`access_grants.ai_monthly_cap_usd` (nullable), tables `ai_allowance_topups`, `ai_allowance_requests`,
`org_settings`. Downgrade drops them (and any personal limits, top-ups, requests and console settings).

## Activity entries

`allowance.changed`, `allowance.topup`, `allowance.requested`, `allowance.request_approved`,
`allowance.request_declined`, `admin.settings_changed`, `admin.device_revoked`, `admin.signed_out`,
`admin.recording_retried`.

## Rollback

`scripts/deploy.sh rollback` returns to the previous release; the old code ignores the new columns and
tables. To remove them as well, run the downgrade to 0023 before rolling back (only if you accept losing
personal limits, top-ups, requests and console settings).

## Deployed 2026-12-21

- **Release** `20261221-080440-248d5d2` (before: `20261218-110249-57c677f`), migration 0024 applied. All
  services healthy, no errors in the logs; worker has `admin.allowance_alert` and `admin.budget_check`.
- **Backup first:** `~/cos/shared/predeploy-20261221/cos-20261221T080433Z.dump` (checksum checked), with
  `env.prod.bak` and `previous-version.txt`; folder mode 700, files 600. Deleted later the same day
  (cleanup below).
- **Approved data deletion** (by the administrator, 2026-12-21):
  - A former user (suspended): the person and all their stored data deleted (676 rows in 15 tables,
    including the Microsoft token cache; no subscriptions, recordings or documents existed). The access
    entry is kept, suspended, so they stay blocked.
  - The whole activity log (412 entries, 2026-11-29 to 2026-12-21): the update/delete trigger was switched
    off for that one transaction and back on before commit (checked: deleting is refused again). The
    first new entry, `admin.audit_log_cleared`, records it; `verify-audit-chain` passes.
- **Found:** suspending someone doesn't stop the background Microsoft sync (the suspended user's mail kept syncing);
  the server disk was 97% full after the deploy because old release images are never removed.
- **Cleanup (approved by the administrator, 2026-12-21, after the deletions):** a fresh dump was taken
  and checked first (`cos-20261221T084651Z.dump` in the `backups` volume; it holds neither the former user's data
  nor the old activity log). Then deleted: the other 402 hourly dumps, all 12 `predeploy-*` folders, 5
  old `.env.prod.bak-*` copies, `releases-backup-20261216`, `~/cos-ci` (old build caches), 104 old
  release images and the whole Docker build cache. Kept: the current (`20261221-080440-248d5d2`) and
  rollback (`20261218-110249-57c677f`) images, base images, all volumes, `.env.prod`, certificates and
  the desktop downloads. Disk went from 97% to 28% used (67 GB free). The backup service keeps writing
  hourly dumps (14-day retention). Deploys still never remove old images: clean them up now and then.
- **Removed by the administrator with sudo (same day):** the old certificate files in `/tmp` (including
  `! PRIVATE KEY INFO !.txt` and `cos_mindteck_com.zip`, which any account could read) and
  `~/cos/shared/certs-backup-20261215-181935`. The live certificate in `~/cos/shared/certs` is unchanged.

## AI usage survives deleted chats (2026-12-21)

**Issue:**
- An administrator's usage showed $0.10 for December: $0 for chat, only meeting notes and background.
- The deploy deleted nothing (migration 0024 unchanged).
- Cause: AI spend is calculated from the rows it was spent on. Five of the administrator's own chats were deleted on 2026-12-21: four between the 11:08 and 12:08 UTC backups, one after 13:10. They held 85 messages and $1.36 of AI cost, and that cost vanished with them.
- The same loss happened when deleting a recording dropped its meeting notes.
- Deleting chats also lowered the monthly-limit spend (`allowance.month_spend`), so anyone could lift themselves back under their limit.
- Chat deletions are not in the activity log. The 5 chats were found by comparing today's backups with the live database.

**Fix (migration 0025, additive: one table):**
- `ai_usage_kept` holds totals only (person, kind, model, UTC day, cost, tokens, organisation-key flag, reply count, source) and no content.
- Before a chat is deleted (by the person, or by retention if `CONVERSATION_RETENTION_DAYS` is set), or a recording's meeting notes are dropped, `app.agent.spend.keep` copies their cost there.
- Usage history, the overview, the budget check and the monthly limit all count it. The limit, as before, leaves out meeting notes.
- Deleting a person deletes their kept rows too (cascade).
- Not covered: background thoughts older than 90 days and reflections older than 365 days are still removed with their cost. That only affects history older than the current month, never limits.

**Restore:**
- The administrator approved restoring the usage only, not the chats (2026-12-21).
- A one-off script read today's 11:08 and 13:10 UTC backups. It counted only chats missing both from the live database and from the backup taken just before the deploy.
- It wrote their totals as `source = 'restored'`, plus the activity-log entry `admin.usage_restored`. Running it again does nothing.
- The former user's usage, deleted with their data on the same morning at the administrator's request, cannot be restored: no backup from before that deletion exists any more.

**Deployed 2026-12-21 14:01 UTC:**
- **Release:** `20261221-140120-4a614be`; the previous release, `20261221-130748-0a757fd`, is kept for rollback.
- **Migration:** 0025 applied.
- **Backup:** `cos-20261221T140115Z.dump` taken first.
- **Checks:** all containers healthy, no errors in the logs.
- **Restore** run at 14:04 UTC:
  - 5 chats, 42 replies, $1.3599 put back as 5 `restored` rows.
  - The administrator's December usage went from $0.10 to $1.46; the organisation total is $12.23.
  - `verify-audit-chain`: intact.
  - Rollback of the restore, if ever needed: `DELETE FROM ai_usage_kept WHERE source = 'restored'`.

**Former user's access entry removed (approved by the administrator, 2026-12-21):** the last
record naming them, their suspended entry in Admin → People, was deleted, and the name was
removed from this runbook. They stay blocked: production admits only people with an access entry
(`check_sign_in`; the allow-lists are empty and they are not a bootstrap admin). Mentions in
other people's synced mail, chats and meetings, and their contact record, were kept as the
administrator chose. Hourly backups keep the entry for 14 days; git history still has the name.
