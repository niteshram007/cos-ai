# Awareness core ("Mind", Phase A)

The assistant notices what changes, decides what matters, thinks about it in the background and
tells the person when something needs them now. Phase A only notices, thinks and tells; it takes
no actions.

## How it works (`backend/app/mind/`)

A beat task, `mind.pulse`, runs every `MIND_PULSE_SECONDS` (default 300) on the `agent` queue.
It does six things for each person. Only step 5 uses a model. Everything else is plain code, so
the mind still thinks with no model configured, once the daily budget is spent, or while the
model is failing.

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

   Each happening has a dedupe key, so it is recorded once in `awareness_events`. Each event
   also records what it is about in `refs` (see "Situations" below).
2. **Attend** (`attention.py`, plain rules). Each event gets a score from 0 to 100 and reasons.
   Events below `MIND_THINK_THRESHOLD` (default 40) are logged but never sent to a model.
3. **Bind** (`situations.py`, plain code). Live events that share a person, organisation, task,
   approval, meeting or thread are grouped into situations. See "Situations" below.
4. **Reason** (`reasoner.py`, plain rules). Rules turn situations into thoughts with
   `source = rules`, at no cost. See "Built-in reasoning" below.
5. **Think** (`loop.py`, optional). This step runs only when a model is configured, the spend is
   within budget, and the rules left room: at most 3 thoughts a pulse in all. Up to 15 pending
   events at or above the threshold go to the light model (Haiku, effort `low`, structured
   output) in one call.
   - The model also sees the 8 most recent thoughts, each marked with who wrote it, and is told
     how many it may add. It adds what the rules missed and doesn't restate them.
   - Its thoughts are stored with `source = model`.
   - Event text is wrapped as untrusted data.
   - Spend is capped per person per day at `MIND_DAILY_BUDGET_USD` (default $0.20). It is
     tracked in Redis, with the `thoughts.cost_usd` sum as the floor.
   - Once the cap is reached, events wait for the model and expire after 6 hours. The rules
     carry on in the meantime.
6. **Surface.** A thought becomes a notification (kind `mind`, linking to `/app/mind`) only when
   all of these hold:
   - a rule or the model marks it as an alert;
   - its score is at least `MIND_ALERT_THRESHOLD` (default 70);
   - it is between 08:00 and 21:00 in the person's time zone;
   - fewer than `MIND_MAX_ALERTS_PER_DAY` (default 6) alerts have gone out that day.

**Chat:** up to 3 recent thoughts that are not dismissed (from the last 6 hours) appear in the
chat agent's situation block, so the assistant knows what it has been thinking about. This is
part of the per-turn block, so it does not affect prompt caching.

**Retention:** events are kept 30 days and thoughts 90 days. Closed situations are kept 30 days.
Pruning runs once a day per person, inside the pulse.

## Situations (working memory)

**References.** Senses tag each event with what it is about:
- `person:<id>` and `name:<full name>`;
- `org:<id>`, only for organisations other than the person's own;
- `task:<id>`, `approval:<id>`, `commitment:<id>`, `meeting:<id>`, `item:<id>`, `thread:<id>`,
  `doc:<id>`, `device:<id>`.

The display names behind these references are kept in `data.labels`. A few rules keep the links
meaningful:
- The person's own record is never a reference, because it would tie every meeting together.
- Attendees of meetings with more than 12 other people are not referenced.
- A commitment that names only a person ("Ravi") is linked to a person record only when exactly
  one person matches that name.

**Live events.** On each pulse, an event from the last 7 days counts only while it is still true
(and only if it scores at least 25):

| Event | Live while |
|---|---|
| Overdue commitment | The commitment is still open |
| Approval | It is still pending |
| Task | It is still in the state the event reported, for up to 48 hours (24 for completed) |
| Meeting soon | Until one hour after it starts |
| Important mail | It is unhandled, for up to 3 days |
| Anything else | For 24 hours |

**Binding.** Live events that share any reference join the same situation, transitively. Each
group is matched to the open situation it overlaps most, so a situation keeps its id as it
grows. Situations left with no live events close.

**Titles and scores.** A situation is titled after the person or organisation most of its events
share, otherwise after its most important event. Its score is that of its strongest event, plus
5 for each further kind of event.

## Built-in reasoning (no model)

Each rule looks inside one situation:

| Rule | Fires when | Kind, score | Alert |
|---|---|---|---|
| `meeting_owes` | A meeting soon with someone the person owes something overdue | concern, 85–90 | yes |
| `meeting_owes` | The same, but the other person owes the item | intention, 65 | no |
| `meeting_mail` | A meeting soon with someone whose important email needs a reply | concern, 75–80 | yes |
| `stuck_task` | A task waiting on an approval that has been pending for hours | concern, 70 (80 after a day) | after a day |
| `pile_up` | 3 or more important emails from one person or organisation | concern, 80+ | no |
| `owe_overdue` | Something the person owes is overdue (on its own) | concern | no |
| `owed_overdue` | Something owed to the person is overdue (on its own) | intention | no |
| `task_failed` | A task failed | concern | no |
| `task_budget` | A task paused because it ran out of budget | concern | no |
| `approval_waiting` | An approval has waited 4 hours or more | concern | no |
| `flagged_mail` | An email carries risk flags | concern | no |
| `busy` | Several kinds of thing involve one person or organisation, and no other rule fired | observation | no |

How a rule thought is recorded:
- **Confidence:** 0.9 when the link is a person id, 0.75 when it rests only on a matching name.
- **Repeats:** each thought stores a `rule_key`. The same key is not used again within 24 hours.
  Keys that encode a level (waiting hours vs a day) let a worsening situation be noted again.
- **Order:** ideas are taken by score, at most 3 a pulse. The rest wait for the next pulse.

**Adding a rule:** write it in `reasoner.py`. It must return an `Idea` with a stable key, then
add a test in `tests/test_mind_reasoning.py`.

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
  - `GET /api/v1/mind` returns state, thoughts (with `source`, `rule`, `confidence` and
    `situation_id`), open situations and events.
  - `POST /api/v1/mind/thoughts/{id}/dismiss` removes a thought from the chat's awareness.
- **Metrics:** Prometheus `cos_llm_tokens_total{route="mind"}`.
- **Database:**
  - Migration `0016` adds `awareness_events` and `thoughts`. It only adds tables, and
    `downgrade` drops them.
  - Migration `0018` adds `situations`, `awareness_events.refs`, and the `source`, `rule`,
    `rule_key`, `confidence` and `situation_id` columns on `thoughts`. Existing thoughts get
    `source = model`, and `downgrade` drops all of these. Events recorded before 0018 have no
    references, so each stays a situation of its own until it ages out.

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

## Phase C: reflection (episodes, diary, lessons)

Code: `backend/app/mind/reflection.py`, `backend/app/agent/recall_tools.py`. Tables `episodes`
and `reflections` (migration `0019`). Worker task `mind.reflect` runs hourly on the `agent`
queue (Redis lock `mind:reflect:lock`). For each person it reflects on yesterday once it is past
`MIND_REFLECT_HOUR` local time (default 02:00), unless that day already has a complete entry.

### Episodes

Each meeting (calendar or recorded unscheduled meeting), conversation with the assistant and
finished task of the day becomes one episode. Episodes are keyed by `source`, so a re-run updates
them rather than adding new ones.
- **Without a model:** plain code writes the summary. For a meeting it is the title, the people
  and the meeting digest if there is one.
- **With the light model:** if one is configured and there is budget, a single call rewrites the
  summaries and names the people in conversations. Those names become `name:` references.
- **Kept summaries:** a plain re-run never replaces a model summary.
- **Retention:** 365 days.

### Recall

Episodes come back in three places:
- **Pulse:** the `meeting_recall` rule. For a meeting within the hour with people met before, it
  writes a thought: "Before “X” at 14:30: last time with Ravi (3 Dec, “Budget review”): …".
  It fires once per meeting and never alerts.
- **Chat situation block:** for today's remaining meetings, what happened last time with the
  same people.
- **Chat tool `recall_memory`:** searches by words or a person's name, newest first.

### Lessons, learning from mistakes

- **Rules, plain code:** a rule is quiet when the person dismissed at least 3 of its notes, and
  at least 60%, over the last 30 days. Quiet rules lose 20 importance and never alert. The
  pulse reads them from the latest diary entry (`tuning.quiet_rules`). A rule that is no longer
  dismissed counts fully again, and the diary says so.
- **Model thinking:** the pulse's model call is shown the notes dismissed in the last 7 days and
  told to avoid notes like them.
- **Model reflection (optional):** at most 3 lessons, either "about_me" (do differently) or
  "about_user" (a preference made clear). It also saves at most 3 durable facts the person
  stated as knowledge facts with source `reflect`. They appear, and can be removed, under Memory.
- **In chat:** "about_me" lessons from the last 7 days are listed in the situation block, and
  the prompt says to follow them.

### Cost

One call per person per day, light model, low effort, at most 4,000 output tokens: well under a
cent. A run is skipped once the day's spend reaches `MIND_DAILY_BUDGET_USD` +
`MIND_REFLECT_MAX_USD`. Its cost counts towards the mind's daily spend. The plan proposed the
Batches API at half price. Batches can take hours to return, and halving a fraction of a cent is
not worth that, so the call is made directly.

### API and UI

- `GET /api/v1/mind` returns `diary` (last 7 entries), `episodes` (last 20) and `reflect_hour`.
- `POST /api/v1/mind/reflect` reflects on today so far, at most once every 5 minutes. The entry
  is marked incomplete (`complete=false`) and the nightly pass replaces it.
- `DELETE /api/v1/mind/episodes/{id}` forgets one memory. The meeting, chat or task itself is
  untouched, and a re-run of that day does not bring the memory back.
- The Mind page has a Diary card, a Memories card with Forget, and a Reflect now button.

## Phase D: presence (voice and one conversation across devices)

### Voice input everywhere

- **Browsers with their own speech service** (Chrome, Edge, Safari) keep using it.
- **Everywhere else** (the desktop app's web view, Firefox, or a web view whose service fails
  with `network`): the mic records one utterance with MediaRecorder. It stops by itself 1.4 s
  after speech ends, or after 30 s at most, and posts the clip to `POST /api/v1/voice/transcribe`.
- **Transcription:** the API puts the clip on the `voice` queue and waits up to
  `VOICE_TIMEOUT_SECONDS` for the answer on a Redis list (`voice:result:<job>`). The `voice`
  service runs the same faster-whisper model as meeting recordings (`STT_MODEL`, already in the
  `stt-models` volume; `VOICE_STT_MODEL` overrides it) with concurrency 1.
- **Privacy:** clips are decoded and transcribed in memory and never stored. Task results carry
  no spoken words.
- **Limits:** a clip is at most 2 MB (`VOICE_MAX_BYTES`) and 60 s of audio. Each person can send
  at most 120 clips an hour (`VOICE_RATE_PER_HOUR`).
- **Turning it off:** `VOICE_ENABLED=false`. `GET /api/v1/voice` then reports it off and the
  server mic is hidden.
- **Development:** the dev compose file has no `voice` service, so server voice times out
  (504) there.

### Hands-free ("Hey COS")

Hands-free is an opt-in toggle under the chat, and the preference is kept per browser. While it
is on and the page is visible, the browser's continuous recognition listens and acts only on
what follows "Hey COS". Variants such as "ok cos" and "hey chief" also work. "Hey COS" on its
own arms it for 8 seconds for the next sentence.
- **When it pauses:** while the assistant works or speaks (so it doesn't hear itself), while the
  mic button is in use, and when the page is hidden.
- **Privacy:** the browser's speech service hears the microphone while hands-free is on. In
  Chrome that is Google. The toggle's tooltip says so.
- **Where it is offered:** only where the browser has a speech service. A server-side wake word
  would mean streaming audio all day to a 2 vCPU server, so there is none.

### Spoken replies, streamed

With voice replies on, each sentence is spoken as soon as it has streamed in, instead of after
the whole reply. Code blocks are skipped.

### One conversation across devices

- **Live sync:** after every chat turn the API publishes `conversation.updated` (conversation id,
  plus the sender's `client_id`). Other open apps on the web, the desktop app or Android refresh
  the conversation if it is open and idle, and reorder the sidebar. The tab that sent the
  message ignores its own event.
- **Continue where you left off:** the home screen offers "Continue “…”" for the most recent
  conversation if it was active in the last 12 hours, whichever device it was on.

### Infrastructure added

A `voice` service in `infra/docker-compose.prod.yml`. It uses the transcriber image, 1 CPU,
1.5 GB memory limit, and the `voice` queue. `deploy.sh rollback` removes it again: the previous
compose file doesn't have it, and `up --remove-orphans` drops it.
