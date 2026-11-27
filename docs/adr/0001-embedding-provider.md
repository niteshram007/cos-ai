# ADR 0001 — Embedding provider

- **Status:** Proposed (default chosen; awaiting confirmation)
- **Date:** 2026-11-27

## Context
pgvector needs embeddings, and Claude does not produce them. The data is the CEO's mail, chats and transcripts, so where the text is sent matters as much as retrieval quality.

## Options
| Option | Pros | Cons |
|---|---|---|
| **Voyage AI** (Anthropic's recommended partner) | Strong retrieval quality; simple API | Another third-party processor; data residency must be reviewed |
| Azure OpenAI embeddings | Data stays in the company's Azure tenant and region; fits Microsoft governance | Another vendor relationship |
| Self-hosted (bge or e5 family) | Data never leaves our infrastructure | GPU or CPU cost, operations burden, usually lower quality |

## Decision (default)
Use **Voyage AI** with a 1024-dimension model behind an `Embedder` interface, so the provider is a configuration choice (`EMBEDDING_PROVIDER`, `EMBEDDING_DIM`). Store the model name on every chunk (`chunks.embedding_model`) so the index can be re-embedded later.

## Consequences
- Changing the dimension needs a migration and a full re-embed (a background job).
- Legal and privacy must approve Voyage as a sub-processor before production data is sent. If they do not, switch to Azure OpenAI.
