# Chat home, sending from chat, and same-chain replies (2026-12-21)

## What people see

Opening the app (`/app`, in the browser and the desktop app) shows the chat with four cards
under the message box:

| Card | Built from |
| --- | --- |
| **Daily brief** | Latest `briefs` row. Marked as not today's when it isn't. |
| **Commitments** | Open `commitments`, both "you owe" and "owed to you". Counts overdue ones. |
| **To-do** | Open commitments the person owes, open reminders (`intentions`, kind `reminder`), and emails flagged "needs reply" in the last 3 days. |
| **Planner** | Today's calendar: meetings, overlaps, and free time between 09:00 and 18:00 in the person's timezone. |

- **Building the cards:** `GET /api/v1/chat/home` builds them from the database with no AI
  call. It also returns a one-line headline, such as "1 overdue commitment, 1 meeting clash,
  2 emails waiting for your reply".
- **Asking:** the person selects one or more cards and either types a question, presses Enter,
  or taps a quick ask.
  - The selected cards are sent as `cards` with the first message of a conversation
    (`POST /api/v1/chat`).
  - The data goes with the message, and the agent answers from it.
  - The person's message shows small chips for the cards it was about. The message is stored
    with `meta.cards`.
- **To-do:** this is the app's own list; there is no Microsoft To Do or Planner link, and no new
  Microsoft permission.
  - The agent keeps the list with `update_todo`: add, done, reopen, dismiss, set_due.
  - Items are `commitments` with direction `i_owe`, origin `manual` for added ones.
  - Each change is audited as `agent.tool.update_todo`. No approval is needed, since nothing
    leaves the app.

## Sending email and Teams messages from chat

- **The approval card shows what will be sent.** An email or Teams message the agent prepares
  appears in the chat, showing:
  - To, Cc and subject;
  - the body;
  - "Reply in the same email chain", for replies.
- **Editing:** the person can **Edit** the message, then **Send**, or **Decline** it.
  - An edit goes through `POST /approvals/{id}/approve` with the edited payload.
  - The edited payload is checked against the tool's input model and the recipient policy
    again.
- **Replies stay in the email chain.**
  - `send_email` and `draft_email` with `reply_to_id` reply into that thread, using Graph
    `messages/{id}/reply` / `createReply`.
  - The reply goes to the newest received message in the same conversation (`thread_id`), so
    the whole chain is quoted.
  - With no `to` given, the reply goes to everyone on that email:
    - the sender, plus the original To, in To;
    - the original Cc in Cc;
    - never the person themselves.
    - Recipients are read from Outlook when available, otherwise from the stored participants.
  - `reply_all=false` replies to the sender only.
  - Anyone added who wasn't on the chain is listed as a warning on the card, because they will
    see the quoted earlier messages.
- **Recipient policy change:** for a reply, everyone on the email being answered (sender, To,
  Cc) now counts as a verified recipient. Before this change, only the sender did.
  - Every other rule is unchanged: approval is still required unless the person's own rule
    allows it, and risk flags still warn.
- **Commitment reminders** ("chase") now go into the original email chain when the commitment
  came from an email that person was on. Otherwise they are a new email, as before, so nobody
  sees a thread they weren't on.
- **Teams:**
  - `post_teams_message` with `chat_id` answers in an existing chat, as before.
  - With `to` (a colleague's work email, internal domains only) it opens the 1:1 chat with
    them, then posts. Opening the chat uses Graph `POST /chats` with `oneOnOne`, which returns
    the existing chat if there is one.
  - This needs `Chat.ReadWrite` and `ChatMessage.Send`. Both are already in production's
    `GRAPH_DELEGATED_SCOPES`.
  - Posting to channels is not included; it would need `ChannelMessage.Send`.

## Tokens

See [token-usage.md](token-usage.md), section "Repeated questions and the chat home".

## Files

- **Backend:**
  - `backend/app/agent/home.py`: card builders and the context block.
  - `backend/app/agent/home_tools.py`: `get_overview`, `update_todo`.
  - `backend/app/api/v1/chat.py`: `GET /chat/home`, the `cards` field, answer reuse.
  - `backend/app/actions/tools.py`, `executor.py`, `policy.py`: same-chain replies and Teams
    by email.
  - `backend/app/intelligence/followthrough.py`: reminders in the chain.
  - `backend/app/intelligence/brief.py`: reuse of an unchanged brief.
  - `backend/app/agent/prompts.py`: `agent-2026-12-21a`.
- **Web:** `apps/web/components/HomeCards.tsx`, `apps/web/app/app/page.tsx`,
  `apps/web/components/chat.tsx` (`ApprovalNotice`), `packages/api-client`.
- **Tests:** `backend/tests/test_chat_home.py`.

## Rollback

There is no database migration. To go back, roll back the release:

```bash
COS_SERVER=user@<server> scripts/deploy.sh rollback
```

or redeploy the previous commit. The Redis keys `homeans:*` and `briefctx:*` expire by
themselves.

## Deploy record: 2026-12-21

- **Release:** `20261221-100525-7aecece`. The previous release, `20261221-080440-248d5d2`, is
  kept as `~/cos/app.prev` for rollback.
- **Backup before deploy:** `cos-20261221T100502Z.dump`, in the backups volume.
- **Database:** no migration; still at 0024.
- **Checks after deploy:**
  - all services healthy;
  - `/healthz` returns 200;
  - `/api/v1/chat/home` returns 401 without a session;
  - the API has `get_overview` and `update_todo` loaded with prompt version
    `agent-2026-12-21a`;
  - no errors in the api or worker logs.
- **Clean-up:** the temporary predeploy copy and dangling build layers were removed. Disk is at
  30%.
