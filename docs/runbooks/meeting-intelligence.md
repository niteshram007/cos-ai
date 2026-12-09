# Runbook: meeting intelligence (master plan phases 2–5)

These features build on meeting recordings (phase 1, [meeting-recordings.md](meeting-recordings.md))
and on Teams transcripts. Everything runs on this server. Nothing new is sent to a third party,
except outbound webhooks, which are off unless an administrator enables them.

## Phase 2: reports and sharing the recap

| Feature | Where | Notes |
|---|---|---|
| Chapters and key questions | Meeting page → Digest | Part of the digest the model writes (digest version `2026-12-08`). Older digests just don't have them. |
| Recurring-meeting recap | Prep pack → "Last time" | Same series (calendar `seriesMasterId`): the last session's summary, open action items and unanswered questions. |
| Recap email | Digest → **Send recap…** | Queued in **Approvals** to the meeting's *internal* attendees only (`INTERNAL_DOMAINS` or the user's own domain). Never sent directly. |

## Phase 3: team sharing and search

- **Share with attendees** (meeting page): the owner shares the notes with colleagues who
  attended. "Share with everyone" only adds people who don't have a share yet. It never
  changes an existing share's transcript setting, and never restores one the owner stopped
  (only choosing that person explicitly does). Grantees see them under **Shared with me**: the digest, plus the transcript only if
  the owner ticked it. They never see the audio, the prep pack or the draft email. **Stop
  sharing** takes effect at once.
- Rule enforced on the server: only the owner shares, and only with internal attendees of
  that meeting. Attendance is checked again on every view, so someone later taken off the
  invite loses access. Everyone else gets 404, even with a share link.
- Audit: `meeting.shared`, `meeting.share_viewed`, `meeting.share_revoked`.
- **Search citations open the moment.** An answer citing a transcript links to the meeting page
  at that point (`/app/meetings/<id>#t=<seconds>`). The page highlights the line and cues the
  player there.
- **Meetings** is now in the sidebar for everyone (recordings work without Microsoft 365).

## Phase 4: analytics, weekly digest, catch-up

- **Meeting analytics and speaking coach** (Settings → Meetings, off by default): talk-time
  share, questions, longest monologue, late start, and optional meeting cost (set a cost per
  attendee-hour). Your own pace and filler words come with tips. Computed from the transcript,
  with no model call. Shown only to the meeting's owner, never in a shared report. There is no
  emotion or sentiment scoring (EU AI Act).
  - Talk time is capped by word count, so silences don't count. Pace can therefore only be
    under-estimated, so only "too fast" is flagged.
- **Weekly meetings digest**: Friday 17:00 in each user's timezone, or **Reports → Weekly
  meetings digest**. One made by hand doesn't cancel Friday's, and weekly digests don't shorten
  the period the daily reports cover. It covers decisions, risks (overdue items, unanswered questions) and next
  week. It costs one light-model call per week, with a plain fallback when there were no
  meetings or the model fails.
- **Catch me up** (desktop, while recording): transcribes and summarises the last 5 minutes on
  the transcription queue. One request at a time per recording, and discarding the recording
  also deletes the result. It shares the queue with full transcriptions, so behind a long
  recording it waits. **Live captions under 3 s are not possible on this server** (2 vCPU, no
  GPU). They need on-device speech-to-text or a GPU; see "Not done".

## Phase 5: follow-through and integrations

- **Nudges** (`followthrough.run`, every 30 min, sent once a day after 08:00 local): one
  summary notification of the commitments due today or overdue (not one alert per item).
- **Remind** (Commitments, items owed to you): a polite reminder email to that person, queued
  for approval. The address comes from the commitment, which may have been taken from someone
  else's message. If you have never emailed that address or shared a meeting with it, you must
  type it to confirm it first, and a different address is refused.
- **"Looks done?"** (daily): the light model compares open commitments with newer messages from
  the same person. It only suggests, and may only cite messages it was shown. Nothing closes on
  its own.
- **Follow through…** (meeting page): queues the recap (internal attendees) and next week's
  session with all attendees at the same time and length, as two approvals.
- **Personal API tokens** (Settings → Integrations; off until `API_TOKENS_ENABLED=true`):
  - Shown once and stored as SHA-256. They last 1–365 days (90 by default) and can be revoked.
  - Creating one needs a recent sign-in.
  - Limited to 120 requests a minute per token.
  - They stop working the moment the owner's access is suspended. Suspending someone also
    revokes their tokens and disables their webhooks.
  - Members don't get tokens when `DESKTOP_ONLY_MEMBERS` is on.
  - Scope `read` covers notes, commitments and search, excluding transcripts.
  - Scope `transcripts` adds transcript text, in search and in full.
  - Read-only API: `GET /api/v1/ext/meetings`, `/ext/meetings/{id}`, `/ext/commitments`,
    `/ext/search?q=`.
  - MCP server for Claude and other assistants: `POST /api/v1/mcp`
    (Streamable HTTP, JSON responses), with `Authorization: Bearer cos_pat_…`. Tools:
    `search_memory`, `list_meetings`, `get_meeting`, `list_commitments`.
  - Secrets are redacted from everything these return.
- **Outbound webhooks** (`OUTBOUND_WEBHOOKS_ENABLED=true` to allow): events
  `meeting.notes_ready` and `weekly.digest_ready`.
  - Formats: Slack (incoming webhook) or signed JSON.
  - Signature: `X-COS-Signature: sha256=HMAC(secret, "<X-COS-Timestamp>.<body>")`.
  - Only https. Private, loopback and reserved hosts are refused at creation and at send time
    (`WEBHOOK_ALLOW_PRIVATE_HOSTS` overrides).
  - Delivery connects to the exact address that was checked (DNS-rebinding safe), with the
    certificate still checked against the host name.
  - Redirects are not followed, and the response body is never read.
  - Each webhook is delivered by its own task, with a 90-second limit.
  - At most 10 webhooks per user. The "Send test" button is rate-limited and gives only
    generic errors.
  - The URL is stored encrypted, because for Slack the URL itself is the secret. It is
    erased on delete. Only the host appears in the UI and the audit log.
  - Payloads carry notes (summary, decisions, actions), never transcripts or audio.

## Settings

| Setting | Default | |
|---|---|---|
| `API_TOKENS_ENABLED` | `false` | Personal tokens, the external API and the MCP server. Data leaves the server through them: an administrator's decision. |
| `API_TOKEN_RATE_PER_MINUTE` | `120` | Per token. |
| `OUTBOUND_WEBHOOKS_ENABLED` | `false` | Sends meeting notes off the server: an administrator's decision. |
| `WEBHOOK_ALLOW_PRIVATE_HOSTS` | `false` | Only for an internal endpoint you trust. |

## Migrations

`0014_meeting_shares` and `0015_api_tokens_webhooks` add new tables only. Roll back with
`alembic downgrade 0013`, which drops shares, tokens and webhooks.

## Not done

- **Live captions under 3 s.** Needs on-device speech-to-text (whisper.cpp in the desktop app)
  or a GPU.
- **Native connectors** (Google Workspace, Jira, Salesforce/HubSpot, Notion). They need
  accounts, OAuth apps and test tenants. Until then, webhooks (Slack, Zapier, Jira Automation)
  and the API and MCP server cover the common cases.
- **macOS recording** is written (`cos-audio-mac` helper, desktop 0.5.1) but not yet compiled
  or tested on a Mac; see the "Mac check" in meeting-recordings.md.
