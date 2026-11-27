# Runbook — incident response

Use this for: suspected compromise of the server, keys or the CEO's session; the agent taking or
proposing an unexpected action; a prompt-injection attempt that got past controls; data
exposure; or Microsoft reporting abuse of the app.

**Severity**
- **SEV1:** any unapproved outbound action, credential/KEK exposure, or data leaving the
  organisation.
- **SEV2:** a control failure without impact (for example, an injection that reached an approval
  card).
- **SEV3:** degraded service.

## 0. First 15 minutes — contain (SEV1/SEV2)

Do these in order. Each step is independent: stop at the step that contains the incident.

1. **Stop the agent from acting.** Stop the workers and the API:
   ```bash
   docker compose -f infra/docker-compose.prod.yml stop worker beat api
   ```
   Approvals cannot execute while `api` is down. Nginx keeps returning 502, which is acceptable.
2. **Cut Microsoft 365 access at the source** (Entra admin center, does not need our server):
   - *Enterprise applications → AI Chief of Staff → Properties → Enabled for users to sign in = No.*
     This blocks new delegated tokens.
   - *Users → CEO → Revoke sessions.* This invalidates refresh tokens, including the ones in our
     token cache.
   - Application access: remove the Exchange RBAC role assignments
     (`Remove-ManagementRoleAssignment`), or delete the app's client certificate/secret under
     *App registrations → Certificates & secrets*. App-only tokens already issued stay valid
     until they expire (up to about 1 hour).
3. **Stop inbound webhooks.** Delete the Graph subscriptions:
   ```bash
   docker compose ... start api   # only if needed for the CLI; keep workers stopped
   docker compose ... exec api python - <<'PY'
   import asyncio
   from sqlalchemy import select
   from app.db.session import get_sessionmaker
   from app.db.models import GraphSubscription
   from app.connectors.microsoft.factory import app_graph_client
   async def main():
       async with get_sessionmaker()() as db, app_graph_client() as g:
           for s in (await db.scalars(select(GraphSubscription).where(GraphSubscription.status == "active"))).all():
               try:
                   await g.request("DELETE", f"/subscriptions/{s.id}")
               except Exception as e:
                   print("delete failed", s.id, e)
               s.status = "deleted"
           await db.commit()
   asyncio.run(main())
   PY
   ```
   Subscriptions also expire on their own within days. Webhooks from deleted subscriptions are
   rejected (unknown clientState).
4. **Rotate exposed secrets** ([key-rotation.md](key-rotation.md)): Anthropic and Voyage keys, the
   Entra certificate, database and Redis passwords. Rotate the Key Vault KEK if the host or vault
   may be compromised.
5. **Revoke dashboard sessions.** Flush the session keys in Redis:
   `redis-cli -a "$REDIS_PASSWORD" --scan --pattern 'session:*' | xargs redis-cli -a "$REDIS_PASSWORD" del`.

## 1. Preserve evidence

Do this before changing data.

```bash
# Audit log integrity and export (append-only, hash-chained)
docker compose ... exec api python -m app.cli verify-audit-chain
docker compose ... exec postgres psql -U cos -d cos -c \
  "\copy (select * from audit_log order by id) to '/tmp/audit_export.csv' csv header"
docker compose ... cp postgres:/tmp/audit_export.csv ./incident-<id>-audit.csv
# Approvals, agent conversations and the items the agent read
docker compose ... exec postgres pg_dump -U cos -d cos -Fc -f /tmp/incident.dump
docker compose ... logs --since 72h > incident-<id>-logs.txt
```

Also export the Entra **sign-in logs** and **audit logs** for the app and the CEO account, and the
Microsoft 365 unified audit log (mail sent, items accessed) for the time window. Record SHA-256
hashes of every exported file. Store them in the incident's restricted evidence location.

## 2. Investigate

- `audit_log` rows with `action` like `agent.tool.%` or `approval.%`: what was read, proposed,
  approved (by whom) and executed.
- For a suspected prompt injection: find the source item. The tool calls' `details.input` show
  what was searched and opened. Check whether the policy engine blocked the action and why.
- Compare executed actions with the Microsoft 365 audit log. Anything in Microsoft 365 that has no
  matching approval row is a SEV1 finding.

## 3. Recover

Fix the root cause, then re-enable in reverse order: secrets rotated → Entra app enabled → CEO
signs in → `api` → `worker`/`beat` → **Connect Microsoft 365** (recreates subscriptions). Watch
the first hour of `cos_*` metrics and the approvals queue.

## 4. Notify and learn

- Notify the CISO and DPO. Personal-data breach timelines under applicable law (e.g. GDPR 72 h
  or the Indian DPDP Act) start when the breach is discovered: the DPO decides on notification.
- Tell the CEO what happened and what was affected.
- Write a blameless post-incident review within 5 working days: timeline, impact, root cause,
  and actions with owners. Add a regression test to the red-team suite for any injection that
  got through.

## Contacts

| Role | Name | Contact |
|---|---|---|
| Incident commander (engineering lead) | | |
| Microsoft 365 / Entra admin | | |
| Security (CISO) | | |
| Data protection officer | | |
| CEO's executive assistant | | |
