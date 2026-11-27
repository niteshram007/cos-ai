# Runbook — production deployment (single host, pilot)

Target for the pilot: one Azure VM (Ubuntu 22.04+, 4 vCPU / 16 GB) in the same region as the
Microsoft 365 tenant, running `infra/docker-compose.prod.yml`. Move to AKS or Container Apps
when more than one executive is served or high availability is required.

## 1. Prerequisites

| Item | Notes |
|---|---|
| DNS name | e.g. `cos.contoso.com` → VM public IP (or Azure Front Door / Application Gateway) |
| TLS certificate | Corporate CA or Let's Encrypt; `fullchain.pem` + `privkey.pem` |
| Entra app registration (production tenant) | Certificate credential; redirect URI `https://cos.contoso.com/api/v1/auth/callback`; permissions and admin consent per [graph-permissions.md](../graph-permissions.md) |
| Exchange RBAC scope + Teams application access policy | Limited to the CEO ([graph-permissions.md](../graph-permissions.md) §3–4) |
| Azure Key Vault | RSA 3072 key `cos-kek`; the VM's managed identity has *wrap key* and *unwrap key* only |
| Anthropic API key and Voyage API key | In Key Vault secrets or the `.env.prod` file (mode 600, owned by root) |
| Network | Inbound 443 (and 80 for redirect) only. Graph webhooks must reach 443 from the internet. Outbound: `graph.microsoft.com`, `login.microsoftonline.com`, `api.anthropic.com`, `api.voyageai.com`, `*.vault.azure.net` |
| Backups volume | Separate managed disk, or sync `/var/lib/docker/volumes/chief-of-staff-prod_backups` to Blob Storage (immutable) |

## 2. Configure

```bash
sudo mkdir -p /opt/cos && cd /opt/cos
git clone <repo> . && git checkout <release-tag>
sudo install -m 600 /dev/null .env.prod   # then edit it
```

`.env.prod` (minimum):

```
APP_ENV=production
PUBLIC_BASE_URL=https://cos.contoso.com
POSTGRES_PASSWORD=<random 32+ chars>
REDIS_PASSWORD=<random 32+ chars>
DATABASE_URL=postgresql+asyncpg://cos:<POSTGRES_PASSWORD>@postgres:5432/cos
REDIS_URL=redis://:<REDIS_PASSWORD>@redis:6379/0
CELERY_BROKER_URL=redis://:<REDIS_PASSWORD>@redis:6379/1
ENTRA_TENANT_ID=...
ENTRA_CLIENT_ID=...
ENTRA_CLIENT_CERT_PATH=/run/secrets/cos-app.pem
ENTRA_CLIENT_CERT_THUMBPRINT=...
ALLOWED_USER_EMAILS=ceo@contoso.com
KEY_VAULT_URL=https://<vault>.vault.azure.net
KEY_VAULT_KEY_NAME=cos-kek
KEY_VAULT_KEY_VERSION=<pinned version>
SESSION_COOKIE_SECURE=true
ANTHROPIC_API_KEY=...
VOYAGE_API_KEY=...
```

Copy the TLS files to `infra/nginx/certs/` and set `server_name` in
`infra/nginx/nginx.prod.conf`. Mount the Entra certificate into the backend containers (add a
read-only bind mount of `/opt/cos/secrets/cos-app.pem` to `/run/secrets/cos-app.pem` in the
`x-backend` block).

## 3. Deploy

```bash
docker compose -f infra/docker-compose.prod.yml --env-file .env.prod build
docker compose -f infra/docker-compose.prod.yml --env-file .env.prod up -d
docker compose -f infra/docker-compose.prod.yml ps        # all healthy; migrate exited 0
```

Smoke checks:

```bash
curl -fsS https://cos.contoso.com/healthz
curl -fsS -X POST "https://cos.contoso.com/api/v1/webhooks/graph?validationToken=ping"   # → ping
docker compose -f infra/docker-compose.prod.yml exec api python -m app.cli verify-audit-chain
```

Then sign in as the CEO's account, run both checks under **Settings → Microsoft Graph connection
checks**, and press **Connect Microsoft 365**.

## 4. Upgrade

1. Read the release notes for migrations and new settings.
2. Take an on-demand backup: `docker compose ... exec backup /bin/sh /backup/backup.sh`.
3. `git checkout <new-tag>`, then `build` and `up -d`. The `migrate` service runs
   `alembic upgrade head` before `api`, `worker` and `beat` start.
4. Run the smoke checks again. Roll back by checking out the previous tag. If a migration must
   be undone, restore the pre-upgrade backup ([backup-restore.md](backup-restore.md)) rather than
   running a downgrade on production data.

## 5. Operating notes

- **Exactly one `beat`.** Never scale `beat`; duplicate beats renew subscriptions and send
  briefs twice.
- **Scaling workers:** `docker compose ... up -d --scale worker=2`. Sync rounds are protected by
  a Redis lock per principal and source, so extra workers are safe.
- **Metrics:** `/metrics` is reachable only from private ranges through Nginx. Scrape it from
  the monitoring host, and alert on: `cos_sync_rounds_total{result="error"}` rate,
  `cos_webhook_notifications_total{result="rejected"}` spikes, `cos_llm_requests_total{result!="ok"}`,
  5xx rate, queue depth, backup age > 2 h, and certificate expiry < 21 days.
- **Logs:** JSON on stdout, rotated by Docker (20 MB × 5). Ship them to Log Analytics or your
  SIEM. Access logs record `$uri` only, so OAuth codes and validation tokens are never logged.
