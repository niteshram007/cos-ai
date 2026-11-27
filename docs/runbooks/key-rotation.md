# Runbook — key rotation

| Secret | Protects | Rotation interval | Procedure |
|---|---|---|---|
| Token KEK (Key Vault key or `TOKEN_ENCRYPTION_KEY`) | Envelope-encrypted MSAL token caches | 12 months, or immediately on suspected exposure | §1 / §2 |
| Entra app certificate | App-only Graph tokens | Before expiry (12 months recommended) | §3 |
| Anthropic and Voyage API keys | LLM and embedding calls | 6–12 months, or on exposure | §4 |
| Postgres and Redis passwords | Data stores | 12 months | §5 |
| TLS certificate | HTTPS | Before expiry | Replace files in `infra/nginx/certs`, `docker compose ... restart nginx` |

How the token KEK works (`app/core/crypto.py`): each token cache is encrypted with a fresh data
key, and the data key is wrapped with the KEK. Every row stores the KEK **version** it was wrapped
with, so old rows keep working after a new version becomes current, and
`python -m app.cli rotate-token-keys` re-wraps them.

## 1. Local KEK (`TOKEN_ENCRYPTION_KEY`, development and small pilots)

1. Generate a new key: `python -m app.cli generate-kek`.
2. Update `.env.prod`:
   ```
   TOKEN_ENCRYPTION_KEY=<new key>
   TOKEN_ENCRYPTION_KEY_VERSION=v2               # was v1
   TOKEN_ENCRYPTION_PREVIOUS_KEYS=v1:<old key>   # read by the CLI only
   ```
3. Restart `api`, `worker` and `beat`. New writes use v2. Rows still on v1 can only be read by
   the CLI at this point, so do step 4 straight away. Until it finishes, users whose cache is
   still on v1 are asked to sign in again.
4. Re-encrypt every row:
   ```bash
   docker compose -f infra/docker-compose.prod.yml exec \
     -e TOKEN_ENCRYPTION_PREVIOUS_KEYS="v1:<old key>" api python -m app.cli rotate-token-keys
   # → rotated=N skipped=M failed=0
   ```
   `failed` > 0 means a row could not be decrypted with any known key; that user signs in again.
5. Remove `TOKEN_ENCRYPTION_PREVIOUS_KEYS` and destroy the old key.

## 2. Azure Key Vault KEK (production)

1. In Key Vault, **create a new version** of the `cos-kek` key (RSA 3072). Do not disable the old
   version yet.
2. Set `KEY_VAULT_KEY_VERSION=<new version>` and restart `api`, `worker` and `beat`. New wraps use
   the new version. Old rows still unwrap, because each row names its version and Key Vault keeps
   the old one.
3. Re-wrap every row: `docker compose ... exec api python -m app.cli rotate-token-keys`.
4. Check that no rows are left on the old version:
   ```sql
   select key_version, count(*) from oauth_token_caches group by 1;
   ```
5. Disable the old key version in Key Vault after 7 days. Keep it, disabled, for the backup
   retention period, so older backups can still be restored without re-sign-in.

The managed identity needs only `wrapKey` and `unwrapKey` permissions on the key (Key Vault RBAC
role *Key Vault Crypto User* scoped to the key, or an access policy with those two operations).

## 3. Entra app certificate

1. Create the new certificate (Key Vault certificate or corporate PKI) and upload its public part
   to the app registration. The old certificate stays valid.
2. Deploy the new PEM, update `ENTRA_CLIENT_CERT_THUMBPRINT`, and restart the backend services.
3. Run **Settings → Application access → Run**.
4. Remove the old certificate from the app registration.

## 4. Anthropic and Voyage API keys

Create the new key in the provider console, update `.env.prod` (or the Key Vault secret), restart
`api` and `worker`, send a chat message, then revoke the old key.

## 5. Database and Redis passwords

1. `ALTER ROLE cos PASSWORD '<new>';` and update `POSTGRES_PASSWORD` and `DATABASE_URL`.
2. For Redis, update `REDIS_PASSWORD`, `REDIS_URL` and `CELERY_BROKER_URL`.
3. `docker compose ... up -d`. All services reconnect.

## Drill (twice a year, in staging)

Rotate the token KEK (§2 in staging, or §1 locally) with a signed-in test principal. Confirm that
`rotate-token-keys` reports `failed=0`, that **Delegated access → Run** still works without signing
in again, and that `verify-audit-chain` passes.
