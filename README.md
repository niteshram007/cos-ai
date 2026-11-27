# AI Chief of Staff

An autonomous Chief of Staff agent for the CEO. It ingests Microsoft 365 (Outlook, Calendar, Teams chats and channels, meetings, transcripts, calls) into an executive memory, briefs the CEO, tracks commitments, and takes actions with approval.

- **Plan:** [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md)
- **Graph permissions and admin steps:** [docs/graph-permissions.md](docs/graph-permissions.md)
- **Local setup:** [docs/runbooks/local-dev.md](docs/runbooks/local-dev.md)
- **Decisions:** [docs/adr/](docs/adr/)

## Status: Phase 1 (Outlook mail and calendar)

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

## Layout
```
backend/   FastAPI app, Celery workers, Alembic migrations, tests
frontend/  Next.js (App Router, Tailwind)
infra/     docker-compose.yml, nginx
docs/      plan, permissions, ADRs, runbooks
```

## Quick start
```bash
make setup && cp .env.example .env && make keygen   # then fill in .env
make test
make up            # full stack on http://localhost:8080
```
For local work without a tunnel, set `PUBLIC_BASE_URL=http://localhost:3000` and `SESSION_COOKIE_SECURE=false`, register `http://localhost:3000/api/v1/auth/callback` as a redirect URI, and run `make dev-api` and `make dev-web`. Webhooks need the public HTTPS tunnel.
