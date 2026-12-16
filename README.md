# AI Chief of Staff

An autonomous Chief of Staff agent for the CEO. It ingests Microsoft 365 (Outlook, Calendar, Teams chats and channels, meetings, transcripts, calls) into an executive memory, briefs the CEO, tracks commitments, and takes actions with approval.

- **Plan:** [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) (Phases 0–5) · [docs/PLATFORM_PLAN.md](docs/PLATFORM_PLAN.md) (desktop, mobile, watch — Phases 6–11)
- **Graph permissions and admin steps:** [docs/graph-permissions.md](docs/graph-permissions.md)
- **Local setup:** [docs/runbooks/local-dev.md](docs/runbooks/local-dev.md)
- **Test with a Microsoft 365 tenant:** [docs/runbooks/microsoft-test-setup.md](docs/runbooks/microsoft-test-setup.md)
- **Next step — real-tenant integration:** [docs/integration-checklist.md](docs/integration-checklist.md)
- **Decisions:** [docs/adr/](docs/adr/)
- **Runbooks:** [meeting recordings](docs/runbooks/meeting-recordings.md) · [meeting intelligence (phases 2–5)](docs/runbooks/meeting-intelligence.md) · [desktop builds (macOS/Windows)](docs/runbooks/desktop-build-macos-windows.md) · [deployment](docs/runbooks/deployment.md) · [on-prem server over SSH](docs/runbooks/deploy-to-server.md) · [Microsoft Entra application proxy](docs/runbooks/entra-app-proxy.md) · [desktop releases](docs/runbooks/desktop-release.md) · [backup & restore](docs/runbooks/backup-restore.md) · [key rotation](docs/runbooks/key-rotation.md) · [incident response](docs/runbooks/incident-response.md) · [pilot plan](docs/runbooks/pilot-plan.md) · [security review](docs/runbooks/security-review-checklist.md)
- **Device protocol:** [docs/device-protocol.md](docs/device-protocol.md)
- **Evals:** [backend/evals/](backend/evals/README.md)

## Status: Phases 0–5 built; real-tenant integration next

| Area | State |
|---|---|
| Entra ID sign-in: backend-for-frontend, MSAL authorization code + PKCE, allowlist, tenant check | ✅ |
| Envelope-encrypted MSAL token cache (AES-256-GCM, key rotation) | ✅ |
| Server-side sessions (Redis) + CSRF | ✅ |
| Graph client: 429/`Retry-After`, 401 refresh, paging, delta, `$batch`, per-mailbox concurrency cap, host pinning | ✅ |
| Webhook endpoint: validation handshake, clientState + tenant checks, burst coalescing, 202 + enqueue | ✅ |
| Subscription manager: create, renew, lifecycle (`reauthorizationRequired`, `subscriptionRemoved`, `missed`) | ✅ |
| Celery queues + beat (renewal every 15 min, delta reconciler every 20 min) | ✅ |
| Schema v1 + Alembic (pgvector HNSW, full-text search, append-only hash-chained audit log) | ✅ |
| Connector SDK interface | ✅ |
| Next.js dashboard: sign-in, Today page with Graph connectivity checks | ✅ |
| Docker Compose, Nginx, CI | ✅ |
| **Phase 1:** mail connector — per-folder delta sync (90-day backfill), archive-aware deletes, 410 resync | ✅ |
| **Phase 1:** calendar connector — `calendarView` delta over a rolling window (recurrences expanded) | ✅ |
| **Phase 1:** notifications trigger coalesced delta rounds; per-source sync lock; resumable checkpoints | ✅ |
| **Phase 1:** ingestion pipeline — text clean-up, quoted-reply stripping, entity resolution (people, orgs), chunking, idempotent upserts | ✅ |
| **Phase 1:** embeddings (Voyage, pluggable) + hybrid retrieval (full-text + pgvector, RRF, person/date filters) | ✅ |
| **Phase 1:** Claude chat agent — read-only tools, streaming (SSE), citations, audit of every tool call, conversation history | ✅ |
| **Phase 1:** dashboard — Today (meetings + inbox), Ask (chat), Settings (sources, time zone, Graph checks) | ✅ |
| **Phase 2:** Teams chats (watermark sync), opted-in channels (delta + replies), meeting transcripts (VTT → speaker turns, linked to calendar), call records (metadata) | ✅ |
| **Phase 3:** per-item extraction (summary, priority, needs-reply, commitments, decisions, risk flags) + importance score; inbox triage; commitments tracker; meeting prep packs (T-30 min); post-meeting digests with follow-up draft; daily brief; notifications; extraction eval | ✅ |
| **Phase 4:** action tools (draft, send/reply, respond to invite, schedule, Teams post, find times); policy engine (recipient verification, internal-only auto rules); approval queue with edit/remember/reject/expiry, re-validation and exactly-once execution; red-team suite as release gate | ✅ |
| **Phase 5:** Prometheus metrics, Key Vault key provider + key rotation CLI, secret redaction before the LLM, private-event stripping, chat rate limit, retention purge, CSP/HSTS, production compose + TLS Nginx, backups/restore, load tests, runbooks, DPIA template | ✅ (pilot, pen test and DPIA sign-off are organisational steps) |
| **Phase 6:** task engine (state machine, planner, budgets, approvals, retries), device pairing + Ed25519 auth, realtime WebSockets + device tool RPC, kill switch; monorepo web app with landing/download pages and Tasks/Devices | ✅ |

## Layout
```
backend/   FastAPI app, Celery workers, Alembic migrations, tests, evals
apps/web/             Next.js: landing page (/), downloads (/download), dashboard (/app/*)
packages/api-client/  typed API client shared by web, desktop and mobile (@cos/api-client)
packages/ui/          shared React UI primitives (@cos/ui)
infra/     docker-compose.yml (dev), docker-compose.prod.yml, nginx, backup scripts
loadtest/  Locust scenarios
docs/      plan, permissions, ADRs, runbooks
```

## Quick start
```bash
make setup && cp .env.example .env && make keygen   # then fill in .env
make test
make up            # full stack on http://localhost:8080
```
For local work without a tunnel, set `PUBLIC_BASE_URL=http://localhost:3000` and `SESSION_COOKIE_SECURE=false`, register `http://localhost:3000/api/v1/auth/callback` as a redirect URI, and run `make dev-api` and `make dev-web`. Webhooks need the public HTTPS tunnel.
