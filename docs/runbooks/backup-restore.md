# Runbook — backup, restore and disaster recovery

## Targets

| | Target | How |
|---|---|---|
| **RPO** (data loss) | ≤ 1 hour for app state (conversations, approvals, commitments, audit log) | Hourly `pg_dump` by the `backup` sidecar; copy off-host |
| **RTO** (time to restore service) | ≤ 4 hours | Scripted restore on a fresh VM; Microsoft 365 data re-syncs itself |

Mail, calendar, Teams and transcript content can always be **re-ingested from Microsoft 365**
(delta sync starts over when `sync_states` is empty). What only exists here, and is the real
reason for backups: the audit log, conversations, approvals and their outcomes, commitments and
their status, briefs, people/organisation curation, and principal preferences.

With managed **Azure Database for PostgreSQL**, also enable its point-in-time restore (7–35 days);
the logical dumps below remain the portable, tested path.

## What a backup contains — and what it does not

- Contains: the whole database, including **encrypted** OAuth token caches.
- Does **not** contain the key-encryption key (Key Vault key or `TOKEN_ENCRYPTION_KEY`). This is
  by design: a stolen dump cannot be used to call Microsoft Graph. Restoring needs the same KEK
  (or a KEK version still able to unwrap). If the KEK is lost, the restore still works; the CEO
  just signs in again.
- Treat dumps as **highly confidential** (they hold the CEO's mail text). Store them encrypted at
  rest, in a separate subscription/account with immutable (WORM) retention, access-logged.

## Backups

The `backup` service in `infra/docker-compose.prod.yml` runs
[`infra/backup/backup.sh --loop`](../../infra/backup/backup.sh): every
`BACKUP_INTERVAL_SECONDS` (default 3600) it writes `cos-<UTC timestamp>.dump` (pg_dump custom
format), checks the archive with `pg_restore --list`, writes a `.sha256`, and deletes dumps older
than `BACKUP_RETENTION_DAYS` (default 14).

On-demand backup (before upgrades):

```bash
docker compose -f infra/docker-compose.prod.yml exec backup /bin/sh /backup/backup.sh
```

On the self-hosted server this is `scripts/deploy.sh backup`. Every deploy and rollback recreates
the `backup` container (`scripts/server/remote.sh`, `up`). It bind-mounts its scripts from the
code folder, which each deploy replaces. Without the recreate, on-demand backups fail with
`cannot open /backup/backup.sh`, though the hourly loop keeps running from memory. If you see that
error, run `docker restart chief-of-staff-prod-backup-1` on the server. The recreated container
takes a backup as it starts, so each deploy also leaves a fresh post-deploy backup.

Off-host copy (example, every hour from cron on the VM):

```bash
azcopy sync /var/lib/docker/volumes/chief-of-staff-prod_backups/_data \
  "https://<account>.blob.core.windows.net/cos-backups" --delete-destination=false
```

Alert if the newest dump is older than 2 hours.

## Restore

[`infra/backup/restore.sh`](../../infra/backup/restore.sh) refuses to restore into a non-empty
database unless `FORCE=1`.

```bash
# 1. Stop writers
docker compose -f infra/docker-compose.prod.yml stop api worker beat
# 2. Create an empty database and restore into it
docker compose -f infra/docker-compose.prod.yml exec postgres createdb -U cos cos_restore
docker compose -f infra/docker-compose.prod.yml exec backup \
  sh -c 'PGDATABASE=cos_restore /backup/restore.sh /backups/cos-<timestamp>.dump'
# 3. Point DATABASE_URL at cos_restore (or rename databases), then start
docker compose -f infra/docker-compose.prod.yml up -d
# 4. Verify
docker compose -f infra/docker-compose.prod.yml exec api python -m app.cli verify-audit-chain
docker compose -f infra/docker-compose.prod.yml exec api alembic current
```

After the restore: open **Settings**. If token caches cannot be decrypted (KEK changed), sign in
again. Press **Sync now** on each source; delta sync fills the gap since the backup.

## Disaster-recovery drill (quarterly, and before the pilot)

1. Pick the latest off-host dump. Record its timestamp (this is your achieved RPO).
2. Provision a fresh VM from the deployment runbook, **with a different hostname**, pointed at a
   **sandbox** Entra app (never let two deployments process the production tenant's webhooks).
3. Restore the dump (steps above) and start the stack. Record the elapsed time (achieved RTO).
4. Verify:
   - `verify-audit-chain` passes and the row counts match the source.
   - Conversations, approvals and commitments are visible in the UI.
   - The sandbox CEO can sign in, and **Sync now** completes.
5. Tear down the drill environment and delete its copy of the data.
6. File the drill report: date, dump used, RPO/RTO achieved vs. target, issues, fixes.

Local rehearsal (no Docker): the scripts were exercised against PostgreSQL 16 + pgvector with
`pg_dump`/`pg_restore` 16. Use the same major version of the client tools as the server.
