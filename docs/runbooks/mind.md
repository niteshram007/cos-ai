# Awareness core ("Mind", Phase A)

The assistant notices what changes, decides what matters, thinks about it in the background and
tells the person when something needs them now. Phase A only notices, thinks and tells; it takes
no actions.

## How it works (`backend/app/mind/`)

A beat task, `mind.pulse`, runs every `MIND_PULSE_SECONDS` (default 300) on the `agent` queue.
It does four things for each person.

1. **Sense** (`senses.py`, no model calls). Database queries over roughly the last 20 minutes:
   - task state changes;
   - new approvals, and approvals waiting more than 2 hours;
   - overdue commitments;
   - meetings starting within 60 minutes;
   - important unhandled mail (insight score ≥ 60, high priority, or needs a reply);
   - new documents;
   - other notifications;
   - devices going online or offline (the previous state is kept in Redis; the first pulse only
     records a baseline).

   Each happening has a dedupe key, so it is recorded once in `awareness_events`.
2. **Attend** (`attention.py`, plain rules). Each event gets a score from 0 to 100 and reasons.
   Events below `MIND_THINK_THRESHOLD` (default 40) are logged but never sent to a model.
3. **Think** (`loop.py`). Up to 15 pending events at or above the threshold go to the light model
   (Haiku, effort `low`, structured output) in one call. The call returns at most 3 short
   thoughts, which are stored in `thoughts`.
   - Event text is wrapped as untrusted data.
   - Spend is capped per person per day at `MIND_DAILY_BUDGET_USD` (default $0.20). It is
     tracked in Redis, with the `thoughts.cost_usd` sum as the floor.
   - Once the cap is reached, events wait and expire after 6 hours.
4. **Surface.** A thought becomes a notification (kind `mind`, linking to `/app/mind`) only when
   all of these hold:
   - the model marks it as an alert;
   - its score is at least `MIND_ALERT_THRESHOLD` (default 70);
   - it is between 08:00 and 21:00 in the person's time zone;
   - fewer than `MIND_MAX_ALERTS_PER_DAY` (default 6) alerts have gone out that day.

**Chat:** up to 3 recent thoughts that are not dismissed (from the last 6 hours) appear in the
chat agent's situation block, so the assistant knows what it has been thinking about. This is
part of the per-turn block, so it does not affect prompt caching.

**Retention:** events are kept 30 days and thoughts 90 days. Pruning runs once a day per person,
inside the pulse.

## Cost

One thought call is about 1–2k input tokens and a few hundred output tokens on Haiku, roughly
$0.0002. A pulse with nothing above the threshold costs nothing. The worst case is a call every
pulse: 288 calls a day, about $0.06, well under the $0.20 cap.

## Operating it

- **Turn it off:** set `MIND_ENABLED=false` and restart the worker and beat. The page shows
  "turned off".
- **"Think now"** on the Mind page (`POST /api/v1/mind/pulse`) runs one pulse for the person, at
  most once a minute.
- **API:**
  - `GET /api/v1/mind` returns state, thoughts and events.
  - `POST /api/v1/mind/thoughts/{id}/dismiss` removes a thought from the chat's awareness.
- **Metrics:** Prometheus `cos_llm_tokens_total{route="mind"}`.
- **Database:** migration `0016` adds `awareness_events` and `thoughts`. It only adds tables, and
  `downgrade` drops them.

## Phase B: promises, speaking first, autonomy

Code: `backend/app/mind/intentions.py`, `backend/app/agent/promise_tools.py`; table `intentions`
(migration `0017`).

### Making promises

- **From chat:** the agent records promises with `make_promise`. It does this when the person
  asks ("remind me at 3 to call Ravi", "tell me when the Acme contract arrives") and when it says
  it will follow up. It can list promises (`list_promises`) and cancel them (`cancel_promise`).
- **Open promises** appear in the chat's situation block, so the assistant knows what it has
  committed to.

### The three kinds

- **reminder:** fires at `due_at`. It may be at most 90 days ahead. A time without an offset is
  read in the person's local time.
- **watch:** fires on the first newly noticed event (email, meeting, document or notification)
  whose subject contains every watch term, ignoring case. It expires after 14 days.
- **self_check:** set by the mind loop for itself. A thought of kind `intention` with
  `check_back_minutes` creates one, and at most 5 can be open. When it comes due it returns as
  an `intention.due` event (score 60), so the next thought weighs it against what is known by
  then. It is never sent to the person directly.

### Speaking first

A reminder or watch that fires does three things:
- posts an assistant notice into the conversation it came from (or the most recent one);
- pushes the notice live to open apps;
- creates a `promise` notification.

The notice is not replayed to the model.

### Autonomy (`MIND_AUTONOMY`)

A promise can carry `then_do`, background work to start when it fires. This setting decides what
happens:
- `suggest`: only offers the work.
- `ask` (default): creates the task with autonomy `ask_plan`, so its plan waits for approval.
- `auto`: starts the task. Risky steps still go through Approvals.

Tasks started this way have origin `mind` and report back into the same conversation.

### API

- `GET /api/v1/mind` also returns `autonomy` and `promises`.
- `POST /api/v1/mind/promises/{id}/cancel` cancels a promise.
