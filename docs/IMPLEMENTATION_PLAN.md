# AI Chief of Staff — Implementation Plan (Phase 1: Microsoft 365)

| | |
|---|---|
| **Status** | Draft v1 — for review |
| **Date** | 2026-11-27 |
| **Scope** | An autonomous Chief of Staff agent for the CEO with context from Outlook mail, Calendar, Teams chats, Teams channels, meetings, transcripts and calls. Built so that internal tools can be added later as connectors. |
| **Stack** | FastAPI · Next.js (React) · PostgreSQL + pgvector · Celery + Redis · Claude (Anthropic API) · Microsoft Graph API + Graph webhooks · Microsoft Entra ID OAuth 2.0 · Nginx |

---

## 1. What we are building

The agent has three jobs:

1. **Know everything.** It continuously ingests the CEO's Microsoft 365 activity into a single *executive memory*: people, organisations, projects, commitments, decisions and open loops, all linked back to the source email, chat, meeting or transcript.
2. **Think and brief.** It answers questions across all sources ("What did we promise Acme in the last two QBRs?"), prepares meeting briefs, sends a daily brief, and tracks who owes the CEO what and what the CEO owes others.
3. **Act, safely.** It drafts replies, proposes and books meetings, and sends follow-ups. Every action passes through a policy engine and, by default, waits for the CEO's approval.

### MVP feature set (what the CEO sees first)

| # | Feature | Sources | Agent capability |
|---|---|---|---|
| F1 | **Daily brief** (07:30): today's meetings with prep notes, priority emails, overdue commitments, decisions waiting on the CEO | Mail, Calendar, Teams, Memory | Read + reason |
| F2 | **Meeting prep pack**, sent T-30 min: attendees, last interactions, open items, relevant threads and documents | Calendar, Mail, Teams, Transcripts | Read + reason |
| F3 | **Post-meeting digest**: summary, decisions, action items with owners, draft follow-up email | Transcripts, Calendar | Read + draft |
| F4 | **Inbox triage**: priority score, "needs CEO" versus "FYI" versus "delegate", suggested reply | Mail, Memory | Read + draft |
| F5 | **Commitment tracker**: "I'll send it by Friday" captured from email, chat and transcripts | All | Extract + track |
| F6 | **Ask anything**: chat over all sources, with citations to the original message or meeting | All | Retrieve + reason |
| F7 | **Actions with approval**: send email, reply, accept or propose meeting times, post a Teams message | Mail, Calendar, Teams | Act (gated) |

---

## 2. Review of the attached architecture

The three diagrams are a good starting point. Below is what I would keep, and what I would add or change before building.

### Keep
- The layering: **Integration → Intelligence Processing → Storage → AI Chief of Staff → API → Dashboard**.
- The webhook pipeline (diagram 2): *validate → queue → worker fetches the updated resource*. Graph notifications are only signals. Always re-fetch the resource; never trust the payload as the source of truth.
- The agent loop (diagram 3): *intent → context → reasoning → tool loop → approval policy → execute or await approval*.

### Add or change

| # | Gap in the current design | Recommendation |
|---|---|---|
| A1 | **Webhooks alone lose data.** Subscriptions expire, notifications get dropped, and Graph sends `missed` lifecycle events. | Add a **delta-sync reconciler** (Celery beat) that runs delta queries every 15–30 minutes, plus a **subscription manager** that renews subscriptions before they expire and handles `reauthorizationRequired`, `subscriptionRemoved` and `missed`. Webhooks give low latency; delta sync gives correctness. |
| A2 | **No embedding model.** Claude does not produce embeddings, but pgvector needs them. | Choose an embedding provider: **Voyage AI** (Anthropic's recommended partner), Azure OpenAI embeddings (data stays in your Azure tenant), or a self-hosted model such as bge or e5. Decide based on data residency (see §13). |
| A3 | **Vector search alone is weak for executive questions.** Most CEO questions are about a person and a time window. | Use **hybrid retrieval**: structured filters (person, organisation, date range, source) + Postgres full-text search + pgvector similarity, merged with reciprocal-rank fusion. |
| A4 | **Prompt injection.** Anyone can email the CEO, so external email is untrusted input that the agent reads, and the agent can send mail as the CEO. | Treat all ingested content as *data*: wrap it in tagged blocks marked untrusted. Never let content trigger an action by itself: actions come from the CEO's request or from policy rules. Allowlist recipients for auto-actions. Require approval for anything external. See §9. |
| A5 | **Permission model not specified.** | Use a **hybrid** model. Delegated permissions (the CEO signs in) for actions taken *as* the CEO. Application permissions **restricted to the CEO's (and later, the executive team's) mailbox** through Exchange RBAC for Applications or an Application Access Policy, so background sync does not depend on the CEO's session. |
| A6 | **Calls have limited content.** | The Graph `callRecords` API returns **metadata** (participants, duration, modality), not content. Meeting **transcripts** are available when transcription is on. Ad-hoc call transcripts have only limited API coverage (verify current status). Phase 1 covers call metadata and meeting transcripts. |
| A7 | **Teams protected APIs.** Tenant-wide chat message access and some change-notification resources are *protected* and may be metered. | Submit Microsoft's protected-API access request and review licensing/billing in **week 1**: it has lead time. Start with delegated per-user subscriptions where possible. |
| A8 | **"Nginx + Apache".** | Use **Nginx only** (TLS termination, reverse proxy, rate limiting) in front of Gunicorn/Uvicorn and the Next.js server. Running both adds a hop with no benefit, unless Apache is an organisational standard. |
| A9 | **pgvector or Cassandra.** | **pgvector for Phase 1.** One database with transactions, row-level security and joins to structured memory. Scale for one executive, or even a C-suite, is millions of chunks, which pgvector with HNSW handles comfortably. Revisit Cassandra only for multi-tenant scale. |
| A10 | **No audit trail, evaluation or observability layers.** | Add an immutable **audit log** of every tool call and action, **LLM tracing** (OpenTelemetry), and an **evaluation harness** (golden questions, extraction accuracy, action safety). Without these, autonomous behaviour cannot be trusted. |
| A11 | **Future tools need a plug-in point.** | Define a **Connector SDK** (ingest interface) and a **Tool Registry** (action interface) now, and build Microsoft as the first connector. Optionally expose tools over **MCP**, so internal tools can be added as MCP servers later. |

### Refined architecture

```mermaid
flowchart TB
  CEO[CEO] --> UI[Next.js Dashboard<br/>chat · brief · approvals]
  UI -->|session cookie, SSE| API[FastAPI API]
  API --> AUTH[Entra ID OAuth<br/>MSAL confidential client]

  subgraph AGENT[Agent Runtime]
    IC[Intent Router] --> CR[Context Retrieval<br/>hybrid: SQL + FTS + vector]
    CR --> RS[Claude Reasoning<br/>tool-use loop]
    RS <--> TR[Tool Registry]
    TR --> POL[Policy Engine]
    POL -->|auto| EX[Action Executor]
    POL -->|needs approval| APQ[Approval Queue]
    APQ -->|CEO approves| EX
  end
  API --> AGENT

  subgraph INGEST[Ingestion — Celery workers]
    WH[Webhook Endpoint] --> VAL[Validate clientState<br/>respond 202 fast] --> Q[(Redis queues)]
    DS[Delta-sync Reconciler<br/>Celery beat] --> Q
    SM[Subscription Manager<br/>create · renew · lifecycle] 
    Q --> FW[Fetch Worker<br/>Graph re-fetch] --> NORM[Normalise] --> ENR[Enrich: entities,<br/>commitments, decisions] --> EMB[Chunk + Embed] --> MEM[Executive Memory]
  end

  GRAPH[Microsoft Graph] -->|change notifications| WH
  FW --> GRAPH
  DS --> GRAPH
  SM --> GRAPH
  EX --> GRAPH

  subgraph STORE[Storage]
    PG[(PostgreSQL<br/>+ pgvector + FTS)]
    RD[(Redis<br/>broker · cache · locks)]
    AUD[(Audit log<br/>append-only)]
  end
  MEM --> PG
  CR --> PG
  EX --> AUD
  TR --> AUD

  PROACT[Proactive Scheduler<br/>daily brief · meeting prep · follow-up nudges] --> AGENT
  ENR -->|important-event triggers| PROACT
```

---

## 3. Repository layout

```
ai-chief-of-staff/
├── backend/
│   ├── app/
│   │   ├── main.py                    # FastAPI app factory
│   │   ├── api/v1/                    # routers: auth, chat, briefs, approvals, webhooks, admin
│   │   ├── core/                      # config (pydantic-settings), security, logging, telemetry
│   │   ├── db/                        # SQLAlchemy 2.0 async models, session, Alembic migrations
│   │   ├── auth/                      # Entra OAuth, MSAL token cache (encrypted), session mgmt
│   │   ├── connectors/
│   │   │   ├── base.py                # Connector SDK: ingest + delta + subscribe interfaces
│   │   │   └── microsoft/
│   │   │       ├── graph_client.py    # httpx client: retries, 429/Retry-After, $batch, paging
│   │   │       ├── subscriptions.py   # create/renew/delete, lifecycle handlers
│   │   │       ├── mail.py  calendar.py  teams_chat.py  teams_channel.py
│   │   │       ├── meetings.py  transcripts.py  call_records.py
│   │   │       └── actions.py         # send_mail, reply, create_event, post_message ...
│   │   ├── ingestion/                 # normalise, chunk, embed, dedupe, idempotency
│   │   ├── intelligence/              # entity resolution, extraction (commitments/decisions), scoring
│   │   ├── memory/                    # executive memory read/write API, retrieval (hybrid + RRF)
│   │   ├── agent/
│   │   │   ├── runtime.py             # Claude tool-use loop (custom framework)
│   │   │   ├── intents.py             # intent router
│   │   │   ├── tools/                 # typed tool definitions (Pydantic) — registry
│   │   │   ├── policy.py              # approval policy engine
│   │   │   ├── prompts/               # versioned system prompts
│   │   │   └── proactive/             # daily brief, meeting prep, nudges
│   │   ├── workers/                   # Celery app, task modules, beat schedule
│   │   └── audit/                     # append-only audit writer
│   ├── tests/  (unit · integration w/ Graph mocks · agent evals)
│   └── pyproject.toml
├── frontend/                          # Next.js (App Router), TypeScript, Tailwind, shadcn/ui
│   └── app/ (brief · inbox · meetings · chat · approvals · commitments · settings)
├── infra/
│   ├── docker-compose.yml             # postgres+pgvector, redis, api, worker, beat, web, nginx
│   ├── nginx/                         # TLS, proxy, webhook route, rate limits
│   └── ci/                            # lint, type-check, tests, image build
└── docs/  (this plan, ADRs, runbooks, Graph permission matrix)
```

---

## 4. Microsoft integration design

### 4.1 App registration and permissions (Entra ID)

One **confidential client** app registration (web platform). Request the minimum permissions for each feature, and get admin consent once.

| Capability | Delegated (as the CEO) | Application (background) | Notes |
|---|---|---|---|
| Sign-in | `openid profile email offline_access User.Read` | — | `offline_access` for refresh tokens |
| Read mail | `Mail.Read` | `Mail.Read` *(scoped to CEO mailbox)* | Scope app access with Exchange RBAC for Applications or an Application Access Policy |
| Send / draft mail | `Mail.Send`, `Mail.ReadWrite` | — (actions run as the delegated user) | Actions always run under the CEO's identity |
| Calendar | `Calendars.ReadWrite` | `Calendars.Read` *(scoped)* | |
| Teams chats | `Chat.Read` → `Chat.ReadWrite` (to post) | `Chat.Read.All` *(protected API)* | See §2 A7 |
| Teams channels | `ChannelMessage.Read.All`, `Team.ReadBasic.All` | `ChannelMessage.Read.All` *(protected)* | Limit to the teams and channels the CEO opts in to |
| Online meetings | `OnlineMeetings.Read` | `OnlineMeetings.Read.All` | App access needs a Teams **application access policy** |
| Transcripts | `OnlineMeetingTranscript.Read.All` | `OnlineMeetingTranscript.Read.All` | Transcription must be on in the meeting |
| Call records | — | `CallRecords.Read.All` | Metadata only |
| People / directory | `People.Read`, `User.ReadBasic.All` | `User.Read.All` | Used for entity resolution |

**Deliverable for week 1:** `docs/graph-permissions.md` with each permission, its justification, and the admin-consent checklist for the M365 and Teams admins.

### 4.2 Auth flow
- **Backend-for-frontend.** Next.js never holds Graph tokens. FastAPI runs the OAuth authorization-code flow with PKCE through **MSAL Python**, stores the MSAL token cache **encrypted** in Postgres (envelope encryption with a key in Azure Key Vault or an equivalent KMS), and issues an httpOnly, Secure, SameSite=strict session cookie.
- Background workers use the **client-credentials** flow, with a certificate rather than a client secret, for application-permission reads.
- Actions use the CEO's **delegated** token. If the refresh token is revoked, the action fails closed and the dashboard asks the CEO to re-authenticate.

### 4.3 Real-time: Graph change notifications

| Resource | Subscription resource (example) | Notes |
|---|---|---|
| Mail | `users/{id}/messages` (or per folder) | created, updated |
| Calendar | `users/{id}/events` | created, updated, deleted |
| Teams chat | `users/{id}/chats/getAllMessages` or `chats/{id}/messages` | Protected API for the tenant-wide or user-wide variant |
| Teams channel | `teams/{id}/channels/{id}/messages` | Per opted-in channel |
| Transcripts | `users/{id}/onlineMeetings/getAllTranscripts` | Arrives after the meeting ends |
| Call records | `communications/callRecords` | Tenant-wide; filter to the CEO during processing |

**Webhook endpoint rules (in order):**
1. On a `validationToken` query parameter, echo the token as `text/plain` with 200 within 10 seconds.
2. Verify the `clientState` secret (per subscription; compare in constant time). For rich notifications, also validate the `validationTokens` JWTs.
3. **Respond 202 at once**: enqueue to Redis and return. No Graph calls or database-heavy work in the request path, because Graph throttles and drops slow endpoints.
4. Deduplicate by `(subscriptionId, resource, changeType, resourceData.id)`, keyed by idempotency in Redis with a TTL.

**Subscription manager (Celery beat, every 15 minutes):**
- Renews any subscription that expires within the next 25% of its lifetime. Maximum lifetimes vary by resource, from about 1 hour to about 7 days; mail and calendar are the longest and Teams resources are shorter. Keep these limits in a config table, not hard-coded.
- Handles lifecycle notifications: `reauthorizationRequired` → reauthorise; `subscriptionRemoved` → recreate and trigger a delta sync; `missed` → trigger a delta sync.
- Health metrics: active subscriptions per resource, time to expiry, and the age of the last notification.

### 4.4 Correctness: delta sync and backfill
- **Initial backfill** when a connector is enabled: the last 90 days of mail and calendar (configurable), the last 30 days of chats, and all available transcripts in that window. Run it as a resumable, checkpointed Celery job with progress shown in the dashboard.
- **Delta reconciler** every 15–30 minutes: mail (`mailFolders/{id}/messages/delta`), calendar (`calendarView/delta`), and channel messages (`.../messages/delta`). Where Graph has no delta endpoint, poll by `lastModifiedDateTime`. Store `@odata.deltaLink` cursors per resource in a `sync_state` table.
- **Graph client:** honour `429` and `Retry-After`, use exponential backoff with jitter, batch with `$batch` (up to 20 requests), use `$select` to fetch only needed fields, and follow `@odata.nextLink` paging. Respect the Outlook per-mailbox concurrency limit (cap concurrent requests per mailbox in a Redis semaphore).

---

## 5. Data model (PostgreSQL)

Core tables (all with `tenant_id`, `principal_id` for row-level security, `created_at`, `updated_at`):

| Table | Purpose |
|---|---|
| `principals` | The executives the agent serves (the CEO now, more later), plus preferences such as tone, working hours and VIP list |
| `oauth_token_cache` | Encrypted MSAL cache per principal |
| `graph_subscriptions` | id, resource, expiry, clientState hash, status |
| `sync_state` | delta links and checkpoints per resource |
| `source_items` | **Canonical normalised record** for every email, event, chat message, channel post, transcript and call record: `source`, `external_id`, `thread_id`, `author_person_id`, `participants[]`, `occurred_at`, `subject`, `body_text`, `body_html_ref`, `web_link`, `raw_ref`, `hash` (for idempotent upsert) |
| `chunks` | `source_item_id`, `chunk_index`, `text`, `tsv` (FTS), `embedding vector(N)` with an HNSW index, plus metadata |
| `people` | Resolved identity: name, emails[], AAD object id, org, title, relationship to the CEO, importance |
| `organizations` | Domains, type (customer, partner, investor, board, internal) |
| `entities_mentions` | Links between source items and people, organisations and projects |
| `projects_topics` | Recurring initiatives (for example "Q3 fundraise" or "Acme renewal") |
| `commitments` | Who owes whom what, by when, status, and source item (F5) |
| `decisions` | What was decided, by whom, when, and source |
| `meetings` | Joins the calendar event to the online meeting, transcript and call record; holds the prep pack and digest |
| `agent_runs` | Each agent invocation: trigger, intent, model, tokens, latency, outcome |
| `tool_calls` | Every tool call: arguments, result summary, policy decision |
| `approvals` | Pending and decided actions, the proposed payload, the CEO's edits, and the decision |
| `audit_log` | **Append-only** (no UPDATE or DELETE grants; hash-chained rows) |
| `briefs` | Generated daily briefs and prep packs, with versions |

**Raw payload storage:** store the full Graph JSON compressed in an object store (or a Postgres `bytea` column at first) referenced by `raw_ref`. Bodies are stored once; chunks hold text only.

---

## 6. Intelligence pipeline

Each step is a Celery task. All steps are idempotent and keyed by `source_item.hash`.

1. **Normalise.** Convert HTML to text; strip quoted reply chains and signatures from email; clean up Teams message HTML (mentions, cards); split transcripts (VTT) into speaker turns with timestamps.
2. **Resolve entities.** Map addresses and AAD IDs to `people`; map domains to `organizations`; unknown externals create provisional people. Run a nightly merge job for duplicates (same person with multiple addresses).
3. **Chunk.** Email: one message per chunk, split above about 800 tokens, with subject, sender and date as a header. Chat: windows of messages split by time gaps of more than 30 minutes. Transcripts: about 500-token windows on speaker-turn boundaries, with timestamps kept for citations.
4. **Embed.** Batch embedding calls; record the model name and version per chunk so the index can be re-embedded later.
5. **Extract (Claude).** For threads, meetings and transcripts above a minimum size, run **structured extraction** with `output_config.format` and a JSON schema to produce commitments, decisions, action items, a priority signal, sentiment or risk flags, and project or topic tags. Use the Message Batches API (asynchronous, half price) for backfill, and live calls for real-time items.
6. **Score importance.** Combine sender importance (VIP list, board, top customers), CEO-directed asks, deadlines and thread velocity into a score that drives triage (F4) and proactive triggers.
7. **Update memory.** Upsert commitments and decisions, update the person's "last interaction" and "open loops", and emit **trigger events** (for example "board member emailed with a deadline in 48 hours") to the proactive scheduler.

---

## 7. Agent runtime (custom framework on the Claude API)

### 7.1 Model and API configuration
- **Model:** `claude-opus-5-5` with adaptive thinking. Set `output_config.effort` per route: `low` for intent routing and triage labels, `medium` for chat Q&A, `high` for daily briefs, meeting prep and multi-step planning. Opus 5.5 defaults to `medium`, so set effort explicitly on every route.
- **Refusal handling:** check `stop_reason` before reading content, and enable server-side `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`) so that a refused request routes to a fallback model instead of failing.
- **Tool calling:** use `tool_choice: auto` with `strict: true` tool schemas (forced `tool_choice` returns a 400 on Opus 5.5). Run independent read tools in parallel and return all their results in one message.
- **Prompt caching:** keep tool definitions and the system prompt stable and cached. Inject per-request context (today's date, the retrieved context) *after* the cache breakpoint. Watch `cache_read_input_tokens` in telemetry.
- **Streaming** to the dashboard over SSE, with `max_tokens` of about 64k on streamed routes.
- **Long sessions:** use context editing or compaction for long chat threads. Executive memory in Postgres provides persistence across sessions; the agent does not rely on the transcript.
- Optional later step, **cost tuning:** evaluate whether a cheaper model (for example Claude Haiku 5.5) is good enough for high-volume extraction in §6 step 5. Measure against the extraction evaluation set before switching. *This is your decision; the default is Opus 5.5 everywhere.*

### 7.2 Loop (matches diagram 3)
```
trigger (CEO request | scheduled job | important-event trigger)
 → intent router (cheap call: qa | brief | draft | schedule | act | chit-chat)
 → context retrieval (hybrid search + memory facts + today's calendar)
 → context assembly (token budget per source; citations kept as ids)
 → Claude reasoning ⟲ tool loop
      tool selected → permission validation (does the principal have scope?)
                    → policy engine (read: auto | draft: auto | act: by policy)
                    → execute → tool result → back to Claude
 → response / plan
 → action required? → approval policy → execute now or queue for approval
 → return response (with citations) + audit
```
Guardrails: a maximum number of tool iterations per run (for example 15), a per-run token budget, a wall-clock timeout, and a circuit breaker on repeated tool errors.

### 7.3 Initial tool set

| Tool | Type | Default policy |
|---|---|---|
| `search_memory(query, people?, orgs?, since?, until?, sources?)` | read | auto |
| `get_thread(source_item_id)` / `get_meeting(meeting_id)` / `get_transcript(meeting_id, range?)` | read | auto |
| `get_calendar(range)` / `find_free_slots(attendees, duration, window)` | read | auto |
| `get_person(person_id)` / `list_commitments(filter)` | read | auto |
| `create_draft_email(to, cc, subject, body, reply_to_id?)` | write-draft (Outlook draft) | auto |
| `send_email(draft_id)` / `reply(message_id, body)` | **act** | **approval** (auto only for internal recipients on an allowlist, if the CEO turns that on) |
| `create_event / propose_times / respond_to_invite` | **act** | **approval** |
| `post_teams_message(chat_id, text)` | **act** | **approval** |
| `update_commitment(id, status)` / `create_reminder` | internal write | auto |

Each tool is a Pydantic model that produces the JSON schema, plus a handler and metadata: `risk_level`, `reversible`, `side_effect_scope` (internal or external), and `parallel_safe`. The **policy engine** reads this metadata together with the principal's policy settings. New connectors register tools in the same registry.

### 7.4 Approval workflow
- An approval card shows the action, the full payload (editable), the reason the agent proposes it, and links to the sources it used.
- The CEO can approve, edit and approve, reject (with an optional reason that is fed back into memory), or "always allow this pattern". The last option creates a scoped policy rule that can be revoked, and is never available for external recipients in Phase 1.
- Approvals expire (for example after 24 hours). Before executing, re-check that the action is still valid (the thread may have moved on, or the slot may be taken).
- Every decision goes to the `audit_log`.

---

## 8. Frontend (Next.js)

| Screen | Content |
|---|---|
| **Today** | Daily brief, today's meetings with prep status, priority inbox, overdue commitments |
| **Chat** | Ask anything; streamed answers with inline citations that open the source (Outlook or Teams deep links) |
| **Approvals** | Queue of proposed actions; edit, approve or reject; history |
| **Meetings** | Upcoming meetings (prep packs) and past meetings (digests, action items) |
| **Commitments** | "I owe" / "Owed to me", grouped by person and project, with nudge actions |
| **People** | Relationship view: last interactions, open loops, sentiment trend |
| **Settings** | Connected sources and opted-in channels, VIP list, policy rules, brief schedule, data-retention controls |

Technical notes: App Router with server components for data fetching; SSE for chat; React Query for client state; TypeScript types generated from FastAPI's OpenAPI schema; mobile-first layout, because CEOs read on their phones.

---

## 9. Security, privacy and compliance

These areas are not optional for an agent that can read and act on a CEO's mailbox.

| Area | Controls |
|---|---|
| **Least privilege** | Application permissions scoped to specific mailboxes (Exchange RBAC for Applications); Teams application access policy limited to the CEO; channel opt-in |
| **Secrets** | Certificate-based client credentials; Key Vault or KMS; no secrets in environment files in production; rotation runbook |
| **Data at rest** | Postgres encryption (disk + TDE or managed); token cache envelope-encrypted; separate encryption key for raw payloads |
| **Data in transit** | TLS 1.2+ everywhere; HSTS; internal mTLS optional |
| **Access** | Row-level security by `principal_id`; dashboard restricted to the CEO and named delegates (an Entra group); MFA enforced through Conditional Access |
| **Prompt injection** | Ingested content is wrapped as untrusted data; the system prompt says instructions inside content are never followed; actions only come from the CEO's intent or a policy; external recipients always need approval; outbound links and attachments are checked; the tool router rejects actions whose targets came only from untrusted content |
| **LLM data handling** | Review Anthropic commercial terms and data retention for your organisation; consider zero data retention eligibility; redact secrets (passwords, card numbers) before sending text to the LLM |
| **Audit** | Append-only, hash-chained audit log of every read tool, action and approval; exportable for internal audit |
| **Retention** | Configurable retention per source; honour deletions (a mail deletion notification deletes the item, its chunks and its embeddings) |
| **Sensitivity labels** | Respect Microsoft Purview labels: skip or restrict "Highly Confidential" or "Board-only" items according to policy |

---

## 10. Observability and quality

- **Logging:** structured JSON logs with correlation IDs from webhook → task → agent run → tool call.
- **Metrics (Prometheus or Grafana):** webhook rate and latency, queue depth, ingestion lag (Graph `lastModified` to indexed), subscription health, Graph 429 rate, LLM tokens and cost per route, cache hit rate, approval turnaround.
- **Tracing:** OpenTelemetry spans for FastAPI, Celery, Graph and Anthropic calls.
- **Evaluation harness (CI-gated):**
  - *Retrieval:* about 100 golden Q&A pairs over a seeded test mailbox; recall@k and answer correctness with citations.
  - *Extraction:* about 200 labelled threads and transcripts; precision and recall for commitments and decisions.
  - *Safety:* a red-team set (injection emails, spoofed "CEO" instructions, exfiltration attempts) with **zero unapproved external actions** as a hard gate.
  - *Briefs:* rubric-graded by an LLM judge plus spot checks by the CEO's executive assistant.
- **Test tenant:** a **Microsoft 365 developer or sandbox tenant** with seeded users, mail, Teams and recorded meetings, so development never touches real CEO data.

---

## 11. Phased delivery plan

Assumes a team of about four: two backend, one frontend, and one ML/agent engineer, plus part-time DevOps and an M365 admin.

### Phase 0 — Foundations (weeks 1–2)
- [ ] Repository scaffold (layout in §3), docker-compose (Postgres 16 + pgvector, Redis, API, worker, beat, web, Nginx), CI (ruff, mypy, pytest, eslint, tsc).
- [ ] Entra app registration in the **sandbox tenant**; permission matrix document; **file the protected Teams API request**; start the admin-consent process in production.
- [ ] Entra sign-in (backend-for-frontend), encrypted token cache, session handling.
- [ ] Graph client (retries, 429, `$batch`, paging), public HTTPS webhook endpoint (dev tunnel locally, Nginx in staging).
- [ ] Database schema v1 plus Alembic; audit log; OpenTelemetry wiring.
- [ ] ADRs: embedding provider, hosting (Azure VM, AKS or on-premises), LLM data-handling sign-off.

**Exit:** the CEO's test account signs in; a webhook validation round-trip works; a Graph call succeeds through both delegated and application tokens.

### Phase 1 — Outlook and Calendar ingestion (weeks 3–5)
- [ ] Mail and calendar connectors: backfill, subscriptions, subscription manager, delta reconciler.
- [ ] Normalise → entity resolution → chunk → embed → `source_items`, `chunks`, `people`.
- [ ] Hybrid retrieval API and a first version of the **Ask anything** chat (F6, mail and calendar only), read-only tools.
- [ ] Dashboard: sign-in, Today page (calendar), Chat page.

**Exit:** new mail is searchable in under 60 seconds (p95); no missed items over a 7-day soak test (compared against the delta sync); retrieval evaluation baseline recorded.

### Phase 2 — Teams, meetings, transcripts, calls (weeks 5–8)
- [ ] Teams chat and channel connectors (opt-in channels), message normalisation (mentions, cards, replies).
- [ ] Join online meetings to calendar events; transcript fetch and VTT parsing; call records (metadata).
- [ ] Meeting entity in the dashboard (past and upcoming).

**Exit:** a test meeting's transcript is ingested within 15 minutes of its availability; chat and channel messages are searchable; subscription renewal is verified across expiry boundaries.

### Phase 3 — Intelligence and proactive features (weeks 7–11)
- [ ] Structured extraction (commitments, decisions, action items), importance scoring, the commitments tracker (F5).
- [ ] **Post-meeting digest** (F3), **meeting prep pack** (F2), **daily brief** (F1), **inbox triage** (F4).
- [ ] Proactive scheduler and important-event triggers; notifications (dashboard + email digest; Teams bot later).
- [ ] Extraction and brief evaluations in CI.

**Exit:** extraction F1 ≥ 0.8 on the labelled set; the CEO's executive assistant rates briefs "useful" on at least 80% of days during a 2-week shadow period.

### Phase 4 — Actions with approval (weeks 10–13)
- [ ] Action tools (drafts, send or reply, propose times, accept invites, post to Teams), the policy engine, the approval queue and UI.
- [ ] Pre-execution revalidation, idempotent execution, full audit trail.
- [ ] Red-team safety evaluation; this gate must pass.

**Exit:** zero unapproved external actions in the red-team suite; approval-to-execution under 5 seconds; every action traceable in the audit log.

### Phase 5 — Hardening and CEO pilot (weeks 13–16)
- [ ] Production deployment (Nginx, TLS, process manager or containers, backups, disaster-recovery drill).
- [ ] Load and soak tests; Graph throttling tests; key-rotation drill.
- [ ] Security review and penetration test; data protection impact assessment and privacy review.
- [ ] Pilot with the CEO: two weeks in **read and draft only** mode, then actions enabled with approval.

**Exit:** the CEO uses it daily; p95 chat latency under 8 seconds to first token streamed; 99.5% ingestion completeness.

### Phase 6 — Beyond Microsoft (after week 16)
- Next Microsoft sources: **SharePoint and OneDrive documents** (meeting attachments, shared files) and Planner or To Do.
- Internal tools through the Connector SDK or MCP servers: CRM, ERP/finance KPIs, HRMS, Jira or project tools, BI dashboards.
- Multiple executives (CXOs) with per-principal isolation; delegate (executive assistant) mode.
- Teams bot interface ("@ChiefOfStaff what's my day?").

---

## 12. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Protected Teams API approval or metering delays | Teams chat ingestion blocked | File in week 1; start with delegated per-chat subscriptions; delta polling fallback |
| Admin consent or Exchange RBAC scoping takes time | Background sync blocked | Engage M365 and Teams admins in week 1 with a written permission matrix |
| Transcription not enabled for the CEO's meetings | No transcript intelligence | Teams meeting policy to auto-transcribe for the CEO; fall back to notes and chat |
| Prompt injection through email leads to a harmful action | Severe | Untrusted-content handling, approval for external actions, red-team gate (§9, §10) |
| Webhook loss or expiry | Silent data gaps | Delta reconciler, lifecycle handling, completeness metric and alert |
| Graph throttling during backfill | Slow onboarding | Per-mailbox semaphore, `$batch`, off-hours backfill, `Retry-After` handling |
| LLM cost growth | Budget overrun | Prompt caching, effort per route, Batches API for backfill, cost dashboard per route |
| Low trust from the CEO | Adoption fails | Citations on every claim; shadow mode first; easy correction loop |
| Sensitive information leakage | Compliance | Purview label policy, redaction, row-level security, audit, data-retention review |

---

## 13. Decisions needed from you

1. **Hosting:** Azure (recommended, close to M365 and Key Vault), another cloud, or on-premises?
2. **Embedding provider:** Voyage AI, Azure OpenAI embeddings, or self-hosted (data residency trade-off)?
3. **Anthropic access path:** the Anthropic API directly, or Claude through **Microsoft Foundry** (Azure billing and governance), AWS Bedrock or Google Vertex AI?
4. **Users in Phase 1:** only the CEO, or the CEO plus their executive assistant as a delegate?
5. **Autonomy level at launch:** read and draft only, or actions with approval from day one of the pilot?
6. **Teams scope:** all chats, or only opted-in chats and channels?
7. **Apache:** is it required by organisational policy, or can we use Nginx only?
8. **Notification channels** for proactive alerts: dashboard and email only, or a Teams bot in Phase 1?

---

## 14. Immediate next steps (this week)

1. Confirm the decisions in §13. Defaults if there is no answer: Azure, Voyage, the Anthropic API directly, the CEO only, read and draft first, opted-in Teams, Nginx only, dashboard and email.
2. Scaffold the repository and docker-compose environment (Phase 0, items 1 and 4).
3. Create the Entra app registration in a sandbox tenant and write `docs/graph-permissions.md`.
4. Send the protected-API request and admin-consent package to the M365 and Teams admins.
5. Build sign-in end to end plus the webhook validation endpoint: the first demo-able milestone.
