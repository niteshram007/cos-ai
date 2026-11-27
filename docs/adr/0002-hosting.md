# ADR 0002 — Hosting and edge

- **Status:** Proposed (default chosen; awaiting confirmation)
- **Date:** 2026-11-27

## Decision (default)
- **Azure**, in the same region as the Microsoft 365 tenant. Phase 0–1 run on a VM with Docker Compose; move to AKS or Container Apps when there is more than one executive or high-availability requirements arrive.
- Managed **Azure Database for PostgreSQL Flexible Server** (pgvector is supported), **Azure Cache for Redis**, and **Key Vault** for the certificate and the token-encryption key (KEK).
- **Nginx only** at the edge (TLS, routing, rate limits). Apache is not used unless organisational policy requires it.
- Graph webhooks need a public HTTPS endpoint; locally, use Microsoft dev tunnels or ngrok pointed at Nginx.

## Consequences
- One Celery beat instance per deployment (enforced by the Compose and deployment specs).
- The KEK moves from an environment variable to Key Vault wrap/unwrap before production (see `app/core/crypto.py`, `KeyProvider`).
