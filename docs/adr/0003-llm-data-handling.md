# ADR 0003 — LLM access path and data handling

- **Status:** Proposed — needs sign-off from security and legal
- **Date:** 2026-11-27

## Decision (default)
- **Anthropic API directly**, model `claude-opus-5-5`. Alternative: Claude on **Microsoft Foundry**, if Azure billing and governance are preferred; the SDK client changes and the agent code does not.
- Review Anthropic commercial terms and data retention for the organisation; ask about zero-data-retention eligibility.
- Redact secrets (passwords, card numbers, one-time codes) from text before LLM calls.
- Respect Microsoft Purview sensitivity labels: items labelled "Highly Confidential" or "Board-only" are excluded from LLM processing unless policy allows them.
- Treat all ingested content as untrusted data in prompts; actions need the CEO's intent plus the approval policy (implementation plan §9).

## Consequences
- Production ingestion with LLM extraction cannot start until this ADR is approved.
