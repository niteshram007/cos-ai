# Data Protection Impact Assessment (DPIA) — AI Chief of Staff

> A template prefilled with what the system does. The DPO completes the assessment, risk ratings
> and sign-off. Adapt it to the applicable law (e.g. GDPR, the Indian DPDP Act 2023) and internal
> policy.

| | |
|---|---|
| System | AI Chief of Staff (pilot) |
| Controller | <organisation> |
| Owner | <engineering lead> |
| DPO | <name> |
| Version / date | v0.1 / <date> |

## 1. Description of processing

**Purpose.** To help the CEO manage communications and commitments. It summarises and searches
their Outlook mail, calendar, Teams chats and opted-in channels, meeting transcripts and call
metadata. It produces briefs, meeting preparation and follow-ups, and drafts or (with explicit
approval) sends messages on the CEO's behalf.

**Data subjects.** The CEO; employees, customers, partners, investors, board members and any other
person who corresponds or meets with the CEO.

**Personal data.** Names, email addresses, job titles, organisation; message and chat content;
meeting titles, attendees and times; meeting transcripts (spoken content attributed to speakers);
call metadata (participants, duration). It may incidentally include special-category data that
appears in communications (health, etc.).

**Sources.** Microsoft 365 (Microsoft Graph), under permissions scoped to the CEO's mailbox,
calendar, chats and meetings.

**Recipients and processors.**

| Processor | Data | Purpose | Location | Retention at the processor |
|---|---|---|---|---|
| Hosting (Azure, <region>) | All stored data | Run the service | <region> | Per our retention |
| Anthropic (Claude API) | Text of items relevant to a request; extraction inputs | Reasoning, summaries, extraction | <per contract> | <per contract / ZDR status> |
| Voyage AI | Text chunks | Embeddings for search | <per contract> | <per contract> |
| Microsoft | Source system | — | M365 tenant region | M365 policies |

**Retention.** Mirrors Microsoft 365: deleted items are removed here at the next sync. Additional
limits are set by configuration: <N days> for ingested content, <N days> for conversations. The
audit log is kept for <N years> (append-only). Backups are kept 14 days.

## 2. Necessity and proportionality

- Lawful basis: <legitimate interests / contract / consent — DPO to determine>.
- Data minimisation: only the CEO's data; Teams channels are opt-in; sync looks back 90 days by
  default; app permissions are scoped to the CEO's mailbox (Exchange RBAC).
- Transparency: notice to employees and frequent external correspondents that the CEO uses an AI
  assistant <how/where>.
- Data-subject rights: access and erasure requests for data that only exists here (e.g. derived
  commitments) are handled by <process>; source data follows Microsoft 365 processes.
- Automated decision-making: none with legal or similarly significant effect. Outbound actions
  require the CEO's explicit approval.

## 3. Risks and mitigations

| # | Risk | Likelihood | Severity | Mitigations | Residual |
|---|---|---|---|---|---|
| 1 | Unauthorised access to the CEO's communications (breach of the server or a backup) | | | Encryption at rest; tokens envelope-encrypted with the KEK in Key Vault; private network; MFA; backups encrypted and off-host; pen test | |
| 2 | Over-collection (more mailboxes or channels than needed) | | | Exchange RBAC scope; opt-in channels; settings reviewed in security checklist | |
| 3 | Disclosure to the LLM or embedding provider | | | Contractual terms/ZDR; secret redaction; sensitivity-label exclusions; minimal context per request | |
| 4 | Inaccurate summaries or extracted commitments attributed to people | | | Citations to source items; EA review during pilot; easy correction/dismissal | |
| 5 | Prompt injection causing disclosure or unwanted actions | | | Untrusted-content handling; policy engine; approval for all external actions; red-team suite | |
| 6 | Retention beyond purpose | | | Delete-sync with M365; configurable retention; backups expire | |
| 7 | Transcripts capture third parties who did not expect AI processing | | | Teams transcription notice; meeting-policy communication; opt-out process | |

## 4. Consultation

<stakeholders consulted: works council/employee representatives where required, CISO, legal>

## 5. Outcome and sign-off

| Decision | |
|---|---|
| Processing may proceed | yes / no / with conditions |
| Conditions | |
| DPO | name, date |
| Owner | name, date |
| Review date | (at least annually, and before adding new data sources or executives) |
