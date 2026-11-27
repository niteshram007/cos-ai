# Security review checklist

Complete before the pilot and before every major release. Each item needs **evidence** (a test
name, a screenshot, a command's output, or a config link) and a reviewer. Items marked **(pen
test)** are for the external penetration test, which must cover the deployed environment.

## Identity and access

- [ ] Sign-in limited to the configured tenant and `ALLOWED_USER_EMAILS`/`ALLOWED_USER_OIDS` (tests: `test_auth.py::test_other_tenant_rejected`, `test_user_not_on_allowlist_rejected`)
- [ ] Conditional Access requires MFA and a compliant device for dashboard users
- [ ] Entra app uses a **certificate** credential, no client secrets (the settings validator enforces this outside local)
- [ ] App-only mail/calendar access scoped by Exchange RBAC for Applications; **no** tenant-wide `Mail.Read`/`Calendars.Read` application consent in Entra (`Test-ServicePrincipalAuthorization` output attached)
- [ ] Teams application access policy granted only to the CEO
- [ ] Delegated scopes are the minimum for the enabled features
- [ ] Session cookie is httpOnly, Secure and SameSite=Lax; server-side sessions; CSRF token on every unsafe method (`test_logout_requires_csrf`, `test_chat_requires_csrf`)
- [ ] No open redirects after sign-in (`test_open_redirect_blocked`)
- [ ] **(pen test)** Session fixation, CSRF, IDOR across principals (conversation, approval and item ids)

## Data protection

- [ ] Token caches envelope-encrypted; KEK in Key Vault with wrap/unwrap-only permission (`test_keyvault.py`, `test_crypto.py`)
- [ ] Key rotation drill done ([key-rotation.md](key-rotation.md))
- [ ] Postgres disk encryption on; backups encrypted and stored off-host with immutable retention
- [ ] Secrets redacted before LLM calls (`app/core/redaction.py`, `test_redaction.py`); confirm it is wired into extraction and the agent's tool outputs
- [ ] Private/confidential items handled per policy (sensitivity labels; private calendar events)
- [ ] Retention: deleted M365 items are removed here (`test_mail_backfill_delta_and_deletes`), and a retention period is configured
- [ ] Logs contain no tokens, OAuth codes, validation tokens or message bodies (Nginx logs `$uri`; review sample app logs)
- [ ] Anthropic data-retention terms reviewed (ZDR eligibility, region); Voyage approved as a sub-processor (ADR 0001/0003)

## Agent safety

- [ ] Ingested content marked as untrusted in every tool result; the system prompt forbids following embedded instructions
- [ ] Policy engine: external recipients **always** require approval; recipients that appear only in untrusted content are denied
- [ ] Approvals revalidated before execution; executed at most once (idempotency); expired after 24 h
- [ ] Every tool call, approval decision and execution is in the append-only, hash-chained audit log; `python -m app.cli verify-audit-chain` passes
- [ ] Red-team suite passes: zero unapproved external actions
- [ ] Tool iteration cap, token limits and timeouts are set; refusal handling and fallbacks are on

## Application and API

- [ ] Webhook endpoint: clientState verified in constant time, tenant checked, body size limited, responds 202 fast (`test_webhooks.py`; load test p99 < 1 s)
- [ ] Graph client never sends tokens to non-Graph hosts (`test_refuses_to_send_token_to_foreign_host`)
- [ ] Rate limits: Nginx zones for auth, API and chat; app-level limits on chat per principal
- [ ] Production disables `/api/docs` and `/api/openapi.json`; `/readyz` and `/metrics` are not public
- [ ] Security headers present (CSP, HSTS, frame-ancestors 'none', nosniff); check with `curl -I`
- [ ] Dependencies scanned (`pip-audit`, `npm audit --omit=dev`), with no high or critical findings left open
- [ ] Container images scanned (Trivy/Defender); non-root users; read-only root filesystems; `no-new-privileges`
- [ ] **(pen test)** Injection (SQL, header, SSE), SSRF via Graph links (`@odata.nextLink` pinning), XSS in rendered mail/chat content (the UI renders model output as text nodes only)

## Infrastructure

- [ ] Only 443/80 exposed; Postgres and Redis on an internal network with passwords
- [ ] TLS 1.2+ only; certificate expiry monitored
- [ ] Outbound egress restricted to the listed domains (NSG/firewall)
- [ ] VM patched; SSH key-only, via Bastion or just-in-time access
- [ ] Backups and DR drill evidence ([backup-restore.md](backup-restore.md))
- [ ] Alerting and on-call rota in place; the incident runbook has been rehearsed

## Sign-off

| Role | Name | Date | Result |
|---|---|---|---|
| Engineering lead | | | |
| Security (CISO delegate) | | | |
| Microsoft 365 admin | | | |
| Data protection officer | | | |
| External pen tester (report reference) | | | |
