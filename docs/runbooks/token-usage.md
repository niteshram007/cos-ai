# Token usage: measuring and limiting model spend

## Measuring

`scripts/server/token_usage.sql` is a read-only report (it sets `default_transaction_read_only`
and a 60 s statement timeout). It covers chat by model and tier, chat per day, the most expensive
calls, tasks and daily reports. Run it from a machine that can reach the server:

```bash
ssh user@<server> 'docker exec -i chief-of-staff-prod-postgres-1 sh -c '"'"'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -F "|"'"'"'' < scripts/server/token_usage.sql
```

Where usage is recorded:

| Source | Where |
| --- | --- |
| Chat turns | `conversation_messages.meta` (`usage`, `model`, `tier`) |
| Background tasks | `tasks.usage` (`steps`, `tokens`, `cost_usd`) |
| Daily reports (not scheduled since 2026-12-17) | `reports.usage` |
| Everything else (extraction, digests, briefs) | Prometheus `cos_llm_tokens_total` only, in-process; it resets when a worker restarts |

## Limits in place

### Chat history replay (`backend/app/agent/conversations.py`)

The prompt cache keeps a conversation prefix for about 5 minutes. After a longer pause, the
next turn pays full price for the whole history again. So:

- Turns before the most recent pause of more than 5 minutes are replayed *condensed*:
  - visible text only;
  - tool calls, tool results and thinking dropped;
  - attached documents replaced by a one-line note that tells the model to call
    `read_document` with the id.
- Turns since that pause are replayed unchanged, so the cache stays valid between turns.

Before this change, every turn re-sent each attached PDF, or up to 150k characters of its text,
and every earlier tool result.

### Task cost budget (`backend/app/taskengine/`)

- Each task has `budget.max_cost_usd`. The default comes from `TASK_MAX_COST_USD` (3.0). Cost is
  estimated with `app/agent/pricing.py`.
- The runner pauses a task with "cost budget reached" before the model call that would start at
  or over the budget.
- Resuming a task that ran out of a budget (steps or cost) grants one more default allowance on
  top of what it has used.
  - Before this change, resuming a task that had hit its step budget paused it again
    immediately.
- Tasks created before this change have no `max_cost_usd`. They use the setting's value.

### Repeated questions and the chat home (2026-12-21)

- **Chat home cards** (`backend/app/agent/home.py`): the daily brief, commitments, to-do and
  planner cards are built from the database with no AI call (`GET /api/v1/chat/home`).
- **Selected cards travel with the message.** When the person selects cards and asks, a compact
  text block of that data goes with the message. The model answers in one pass instead of
  several tool round trips, each of which re-sends the whole prompt.
  - Those turns always use the standard tier, so words like "brief" or "plan" don't upgrade
    them to the high-effort tier.
- **Same question, same data: no AI call.** A card question in a new conversation is keyed on:
  - the message;
  - the selected cards;
  - a hash of the cards' data;
  - the prompt version.

  The answer is kept in Redis (`homeans:<person>:<hash>`) for 3 hours.
  - Asking the same thing again while the data is unchanged replays that answer. It shows as
    the `local` tier, is stored with `meta.reused`, and makes no model call.
  - Any change to the data (a new commitment, a meeting moving, the planner's quarter-hour
    clock) gives a new key.
  - Only answers that used read-only tools are kept. Nothing that proposed an action, changed
    the to-do or saved memory is kept.
- **One read tool for the day.** `get_overview` returns brief, commitments, to-do and planner in
  a single tool call, instead of the model searching mail, calendar and commitments separately.
- **Daily brief "regenerate"** (`POST /api/v1/briefs/generate`): when today's brief was written
  from exactly the same data, the existing brief is returned with no AI call. This uses the
  Redis key `briefctx:<person>:<date>`, kept for 26 hours.
