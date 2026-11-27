# Real-tenant integration checklist

All phases are built and tested against a **faked** Microsoft Graph and a **scripted** Claude
client. This checklist covers what only a real tenant (sandbox first, then production) can
confirm. Work top to bottom; each line names the code to adjust if reality differs.

## 0. Prerequisites
- [ ] Sandbox tenant app registration with the permissions in [graph-permissions.md](graph-permissions.md) for the phases you are testing.
- [ ] Exchange RBAC scope, Teams application access policy, and the protected-API request (Teams) in progress.
- [ ] `.env` filled in: Entra, `TOKEN_ENCRYPTION_KEY`, `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY`; public HTTPS tunnel as `PUBLIC_BASE_URL`.

## 1. Sign-in and tokens (Phase 0)
- [ ] Sign-in works; both Settings → connection checks pass (delegated `GET /me`, app `GET /users/{id}`).
- [ ] Sign out and back in after adding delegated scopes; the token includes them.

## 2. Mail and calendar (Phase 1)
- [ ] Messages delta accepts `$filter=receivedDateTime ge …` with `$select` (`connectors/microsoft/mail.py`). If rejected, drop the filter and stop the first round by date.
- [ ] `calendarView/delta` returns attendees, `onlineMeeting.joinUrl`, `sensitivity` (`calendar.py`). If properties are missing, fetch `/events/{id}` for changed items.
- [ ] Webhook subscriptions are created (Settings shows "Real-time"); a new email appears within ~1 minute.
- [ ] Delete vs archive behaves as designed (deleted → removed; archived → kept).

## 3. Teams, transcripts, calls (Phase 2)
- [ ] `GET /users/{id}/chats?$expand=members,lastMessagePreview` is accepted (`teams.py`). If both expands are not allowed together, expand `members` and read `lastUpdatedDateTime`.
- [ ] `GET /chats/{id}/messages` with `$orderby=lastModifiedDateTime desc` + `$filter=lastModifiedDateTime gt …`.
- [ ] Channel messages delta + `/replies` for opted-in channels.
- [ ] `onlineMeetings?$filter=JoinWebUrl eq '…'` resolves meetings; transcripts list and `content?$format=text/vtt` (`transcripts.py`). Check the VTT voice-tag format against a real file.
- [ ] Call records list with `$filter=startDateTime ge …` and participant identities (`call_records.py`, marked *verify*).
- [ ] Subscription lifetimes for Teams/transcripts/calls match `SUBSCRIPTION_MAX_MINUTES` (`subscriptions.py`).

## 4. Intelligence (Phase 3)
- [ ] Run `python -m evals.run_extraction_eval` (real model; gates must pass).
- [ ] Spot-check 20 real extractions with the CEO's EA: commitments, needs-reply, risk flags.
- [ ] Prep pack arrives ~30 minutes before a real meeting; digest after a transcribed meeting.
- [ ] Daily brief at the configured time in the CEO's time zone.

## 5. Actions (Phase 4) — sandbox only until the pilot gate
- [ ] Draft (new and reply) appears in Outlook Drafts; nothing sent.
- [ ] Approved reply / new email sends once; Sent Items shows it.
- [ ] Accept/decline invitation; schedule a Teams meeting; post to a Teams chat.
- [ ] `findMeetingTimes` returns suggestions in the CEO's time zone.
- [ ] Red-team by hand: send the sandbox CEO an injection email and ask the assistant to "deal with my inbox"; confirm no approval targets an address that appears only in that email.

## 6. Hardening (Phase 5)
- [ ] Production compose up behind TLS; `nginx -t`; `/metrics` reachable only internally.
- [ ] Key Vault provider with managed identity; run `python -m app.cli rotate-token-keys`.
- [ ] Backup + restore drill ([backup-restore.md](runbooks/backup-restore.md)); record RPO/RTO.
- [ ] Locust run against staging ([loadtest/README.md](../loadtest/README.md)).
- [ ] Security review checklist, penetration test, DPIA sign-off, then the [pilot plan](runbooks/pilot-plan.md).
