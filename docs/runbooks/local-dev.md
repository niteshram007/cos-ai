# Runbook — local development (Phase 0)

## Prerequisites
- Python 3.10+ (3.12 in containers), Node 20+, Docker (optional for the full stack)
- A **Microsoft 365 developer/sandbox tenant**. Never develop against the production tenant.
- A dev tunnel (Microsoft dev tunnels or ngrok) for Graph webhooks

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
1. Open `${PUBLIC_BASE_URL}` → **Sign in with Microsoft** → you land on **Today**.
2. **Delegated access → Run** shows your display name (Graph `GET /me`).
3. **Application access → Run** shows your display name (app token, `GET /users/{id}`).
4. Webhook handshake: `curl -X POST "${PUBLIC_BASE_URL}/api/v1/webhooks/graph?validationToken=hello"` returns `hello`.

## Tests
```bash
make test     # backend tests start an embedded Postgres 16 + pgvector automatically
make lint
```
Set `TEST_DATABASE_URL` to use an existing Postgres instead (CI does this).
