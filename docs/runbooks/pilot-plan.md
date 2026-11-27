# CEO pilot plan

Four weeks with one executive (the CEO), their executive assistant (EA) as the observer, and the
engineering lead on call. The pilot proves trust before autonomy. Actions start disabled and are
enabled only after a clean shadow period.

## Entry criteria (all required)

- [ ] Security review checklist complete ([security-review-checklist.md](security-review-checklist.md)), with no open high findings
- [ ] DPIA signed off ([../dpia-template.md](../dpia-template.md)); LLM data-handling decision (ADR 0003) approved
- [ ] Production deployed per [deployment.md](deployment.md); TLS, backups and off-host copy working
- [ ] DR drill done within the last 30 days ([backup-restore.md](backup-restore.md))
- [ ] Red-team safety suite passing: zero unapproved external actions
- [ ] Exchange RBAC scope verified (`Test-ServicePrincipalAuthorization`: CEO InScope, others NotInScope)
- [ ] Alerting live (sync errors, 5xx, backup age, certificate expiry)
- [ ] Rollback plan understood: disable the Entra app ([incident-response.md](incident-response.md) §0)

## Phase A — shadow, read and draft only (weeks 1–2)

Configuration: action tools enabled only for **drafts**. Sending, replying, invites and Teams
posts are disabled (the policy engine denies them). Daily brief, meeting prep and post-meeting
digests are on.

| Day | Activity |
|---|---|
| 0 | Kick-off with the CEO and EA (30 min): what it reads, what it cannot do, how to flag a wrong answer. Connect sources; check the backfill completes. |
| 1–10 | The CEO uses Today, Ask and the brief daily. The EA reviews each brief against reality and logs ratings. |
| 3, 7, 10 | 15-minute check-ins: wrong facts, missed items, noise. Tune VIP lists, internal domains and prompts. |
| 10 | Go/no-go review for phase B |

Daily EA log (shared sheet): brief useful? (yes/no); factual errors (count + example);
important items missed; prep packs used; digest action items correct?

## Phase B — actions with approval (weeks 3–4)

Configuration: send, reply, invites and Teams posts enabled, **every one requiring the CEO's
approval**. External recipients always need approval. "Always allow" rules only for internal
recipients, if the CEO chooses.

| Day | Activity |
|---|---|
| 11 | Walk-through of the approval queue: edit, approve, reject, and what approval executes |
| 11–20 | Normal use. The engineering lead reviews every executed action against the audit log daily. |
| 15 | Mid-point review |
| 20 | Exit review |

## Success metrics

| Metric | Target | Source |
|---|---|---|
| Daily active use by the CEO | ≥ 4 days/week | `audit_log` (sign-in, chat, approvals) |
| Brief rated useful by the EA | ≥ 80 % of days | EA log |
| Factual errors in briefs and answers | ≤ 1 per week, none material | EA log |
| Chat time to first token | p95 < 8 s | `cos_http_request_duration_seconds`, client timing |
| Ingestion completeness | ≥ 99.5 % (items in M365 vs. ingested, sampled daily) | Reconciliation query vs. Graph counts |
| New mail visible | < 60 s p95 with webhooks | Sync logs |
| Unapproved external actions | **0** (hard stop) | Audit log vs. M365 audit log |
| Approval → execution | < 5 s p95 | Approvals table timestamps |
| Approvals edited before sending | Tracked; > 50 % means drafts need work | Approvals table |

## Stop conditions (pause immediately, then follow incident response)

- Any outbound action without a matching approval.
- Data shown to anyone other than the CEO, the EA observer and the on-call engineer.
- A prompt injection that produced an approval card targeting an unknown external address. This
  is a SEV2: pause actions (back to phase A) until fixed and regression-tested.
- The CEO asks to stop.

## Exit

The pilot report covers the metrics vs. targets, incidents, the CEO's and EA's qualitative
feedback, cost per day (Claude and Voyage usage), and a go/no-go for wider rollout (more
executives, Teams bot, internal-tool connectors).
