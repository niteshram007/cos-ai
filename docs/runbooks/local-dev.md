# Runbook — local development (Phase 0)

## Prerequisites
- Python 3.10+ (3.12 in containers), Node 20+, Docker (optional for the full stack)
- A **Microsoft 365 developer/sandbox tenant**. Never develop against the production tenant.
- A dev tunnel (Microsoft dev tunnels or ngrok) for Graph webhooks

## Layout
The web front end is an npm-workspaces monorepo at the repo root: `apps/web` (Next.js: landing
page at `/`, downloads at `/download`, the signed-in dashboard under `/app`), plus shared
`packages/api-client` and `packages/ui`. Run `npm install` once at the repo root (`make setup`
does this); there is no separate `frontend/` folder any more.

## 1. Install
```bash
make setup
cp .env.example .env
make keygen          # paste into TOKEN_ENCRYPTION_KEY
```

## 2. Register the Entra app (sandbox tenant)
1. Entra admin center → **App registrations → New registration**: single tenant, platform **Web**.
2. Start a tunnel to port 8080 (Nginx) or 3000 (Next.js dev). Set `PUBLIC_BASE_URL` to the tunnel URL.
3. Add the redirect URI `${PUBLIC_BASE_URL}/api/v1/auth/callback`.
4. **Certificates & secrets** → add a client secret (sandbox only) and put it in `ENTRA_CLIENT_SECRET`.
5. **API permissions** → Delegated `User.Read`; Application `User.Read.All` → **Grant admin consent**.
6. Fill `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` and `ALLOWED_USER_EMAILS` (your test "CEO" account).

## 3. Run
Option A — everything in Docker:
```bash
make up        # postgres, redis, migrate, api, worker, beat, web, nginx on :8080
```
Option B — processes locally (needs Postgres 16 with pgvector and Redis running):
```bash
make migrate
make dev-api     # :8000
make dev-worker
make dev-beat
make dev-web     # :3000, proxies /api → :8000
```
For option B with a tunnel pointed at :3000, set `SESSION_COOKIE_SECURE=true` (the tunnel is HTTPS).

## 4. Phase 0 exit checks
1. Open `${PUBLIC_BASE_URL}` (the landing page) → **Sign in** → **Sign in with Microsoft** → you land on **Today** (`/app`).
2. **Delegated access → Run** shows your display name (Graph `GET /me`).
3. **Application access → Run** shows your display name (app token, `GET /users/{id}`).
4. Webhook handshake: `curl -X POST "${PUBLIC_BASE_URL}/api/v1/webhooks/graph?validationToken=hello"` returns `hello`.

## 5. Phase 1: connect mail and calendar
1. Choose the sync mode:
   - **Sandbox without Exchange RBAC scoping yet:** set `GRAPH_SYNC_AUTH=delegated` and
     `GRAPH_DELEGATED_SCOPES=User.Read,Mail.Read,Calendars.Read`, add those delegated permissions
     to the app registration, then sign out and back in so the token includes them.
   - **Recommended:** `GRAPH_SYNC_AUTH=app`, with Mail.Read and Calendars.Read granted through
     Exchange RBAC for Applications ([graph-permissions.md](../graph-permissions.md) §3).
2. Set `ANTHROPIC_API_KEY` (chat) and `VOYAGE_API_KEY` (semantic search; without it search is
   full-text only).
3. **Settings → Connect Microsoft 365.** A worker creates the webhooks (they need the public HTTPS
   tunnel; if creation fails, data still syncs every 20 minutes) and starts the backfill.
4. Watch **Settings → Data sources** until both show **Synced**. Then open **Today** and **Ask**.

Exit checks for Phase 1:
- A new email appears in **Today → Inbox** within about a minute (webhook) or 20 minutes (poll).
- Deleting an email removes it; archiving it does not.
- **Ask** answers "What's on my calendar today?" with citations that open Outlook.

## Tests
```bash
make test     # backend tests start an embedded Postgres 16 + pgvector automatically
make lint
```
Set `TEST_DATABASE_URL` to use an existing Postgres instead (CI does this).
