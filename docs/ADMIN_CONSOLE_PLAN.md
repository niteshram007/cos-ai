# Admin console plan: monthly AI limits and a fuller console

Status: **built 2026-12-21, all three phases**, with the recommended answer to each decision below
(meeting notes outside the limit; any admin can grant more; members can ask for more; an organisation
budget that alerts admins at 80% and 100% with no hard stop). How it works and how to run it:
`docs/runbooks/admin-console.md`. The rest of this page is the original proposal.

## Where the console is today

| Page | What an admin can do |
|---|---|
| People | Invite by email, change role, suspend, set a password, reset two-step verification, choose a person's AI model, add a note; activity log at the bottom |
| AI models | The organisation's Claude key and model endpoints; approve people's model requests |
| Usage | This month per person: replies, tokens, background, estimated cost, allowance used |
| API access | List and revoke API tokens |

**Gaps:**
- **Monthly limit.** One server-wide setting (`AI_MONTHLY_CAP_USD=10` in the server's settings file). Changing it means editing that file and restarting the services. You can't give one person more, and a person who reaches it has no way to ask for more.
- **No overview.** You can't see spend against last month, who is close to their limit, or problems such as the missing Teams permission or a failed transcription.
- **Usage page.** It shows only the current month: no history, no breakdown by kind, no export. It doesn't include meeting notes.
- **Settings needing a server change.** Several organisation settings can only be changed by editing the server: work-only chat, recording rules, audio retention, accurate upload transcription.
- **Sessions and devices.** An admin can't see or end someone's sessions or devices.

## Phase 1: monthly AI limits (the request)

**What the admin gets**
- **Default limit, editable in the console.** Settings → AI limits: the organisation's default monthly limit per person (now $10). It takes effect at once, with no restart. The server setting stays as the fallback.
- **Per-person limit**, on the person's row and in the Usage table. Three choices:
  - *Default ($10)*.
  - *Custom amount*, for example $25.
  - *No limit*.
- **One-off top-up.** For example, "Add $5 for December only". It ends with the month, and the person goes back to their limit in January.
- **Limit column on People.** Each person shows a bar like "$7.40 of $10", with filters for *Near limit (80%+)* and *Limit reached*.
- **Requests for more.** When someone hits their limit, the chat notice offers **Ask for more**, with an optional reason. The request appears on the People page and the new Overview. The admin answers by approving a top-up, raising the limit, or declining. The person is notified either way.
- **Alerts:**
  - The person gets a notification at 80% and at 100%.
  - Admins get one when someone reaches the limit, with a **Raise limit** button.
- **Audit.** Every change is recorded, with old value, new value, who made it and the reason (`allowance.changed`, `allowance.topup`, `allowance.request.*`).

**What counts**

Chat, reports and the background assistant on the organisation's key count toward the limit, as now. Replies made with a person's own key don't count. Meeting notes stay outside the limit so summaries never stop; see decision 1.

**Data (additive, no change to existing columns)**
- `access_grants.ai_monthly_cap_usd`: empty means the default, 0 means no limit, any other number is the person's limit.
- A new table `ai_allowance_topups`: person, month, amount, reason, granted by, time.
- A new table `ai_allowance_requests`: person, month, amount asked, reason, status, decided by.
- A new table `org_settings`: key, value, updated by, updated at. It holds the default limit now, and the Phase 3 settings later.

**API (existing calls keep working)**
- `PATCH /admin/users/{id}` accepts `ai_monthly_cap_usd`.
- `POST /admin/users/{id}/allowance-topups`.
- `GET/POST /admin/allowance-requests`, and `POST /agent/allowance-requests` for members.
- `GET/PUT /admin/settings`.
- `/agent/usage` returns the person's own limit and any top-up. The side panel and Settings already show it.

**Tests**
- Limit resolution: default, custom, no limit, top-up, month rollover.
- The chat notice at the person's own limit.
- Members can't change limits.
- Audit entries are written.
- Changes take effect at once, because the 60-second cache is cleared on change.

## Phase 2: console layout and People

- **Overview, the new landing page.** It shows:
  - spend this month against last month, as a daily chart;
  - top spenders, and people near or at their limit;
  - pending requests (AI models, more allowance);
  - system health: the transcription queue, failed recordings with **Retry**, last backup, the Anthropic key check, and Microsoft permissions (for example "Presence.Read.All not granted: calls can't be detected");
  - recent admin activity.
- **People, redesigned.**
  - **Table:** search; filters for role, status, near limit and two-step off; columns for last sign-in, devices, and spend against limit.
  - **Detail panel for each person, with four tabs:** Access (role, status, password, two-step), AI (model, limit, top-ups, requests), Devices & sessions (list, sign out everywhere, revoke a device), Activity.
  - **Bulk actions:** invite several (paste emails), suspend, set a limit for the selected people.
- **Usage:**
  - a month picker with history;
  - a breakdown by kind (chat, meeting notes, reports, background) and by model;
  - a daily chart and CSV export;
  - meeting notes included.

## Phase 3: organisation settings and operations

- **Settings page, all changes audited:**
  - work-only chat on or off;
  - recording rules (allow automatic recording, ask first for external meetings, titles never recorded);
  - audio retention;
  - accurate upload transcription on or off.
- **Recordings and transcription:** in progress, failed (with retry), accurate passes waiting.
- **Activity log as its own page:** filters by person, action and date, plus export.
- **Security:** active sessions across the organisation, force sign-out, and who has two-step verification off.

## How it's delivered

- **One phase at a time**, each with backend and web tests and a check in the browser, then deployed only with your approval, after a backup.
- **Database changes are additive only**, through migrations, with a rollback for each.
- **Members' screens** change only where they meet the limit: the notice and Ask for more.
- **Size:** Phase 1 is the smallest and most urgent. Phases 2 and 3 are larger and can be split further if you want parts sooner.

## Decisions for you (recommended answer first)

1. **Meeting notes and the limit:** keep them outside the limit (recommended: notes never stop), or count them.
2. **Who can grant more:** any admin (recommended), or only the person who set up the server.
3. **Ask for more:** members can request more (recommended), or only admins act.
4. **Organisation budget:** add an overall monthly budget with an admin alert at 80% (recommended: alert only, no hard stop), or none.
