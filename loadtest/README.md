# Load and soak tests

Run against **staging** only. The webhook test sends forged notifications on purpose (they must
be rejected with 202), and the optional chat test spends Claude tokens.

```bash
pip install locust
```

## Scenarios

| Class | What it simulates | Pass criteria |
|---|---|---|
| `GraphWebhookBurst` | Graph posting 1–20 notifications per request in bursts (10% forged clientState), plus validation handshakes | 202 for every batch; p99 < 1 s; never > 3 s; zero 5xx |
| `DashboardReader` | The dashboard polling Today, search and sources with a session cookie | p95 < 300 ms for reads, < 800 ms for search; zero 5xx |
| `ChatUser` (opt-in) | One chat question per minute per user | stream completes (`event: done`); time to first token < 8 s at p95 |

## Setup

1. Sign in to staging as a test principal and copy the `cos_session` cookie.
2. Pick an active row in `graph_subscriptions` for that principal. The webhook only stores a hash
   of the clientState, so create a dedicated load-test subscription with a known clientState, or
   accept that all notifications are rejected (the endpoint still has to answer 202 quickly).
3. Run:

```bash
COS_SESSION=... COS_TENANT_ID=... COS_SUBSCRIPTION_ID=... COS_CLIENT_STATE=... \
  locust -f loadtest/locustfile.py --host https://cos-staging.example.com \
  --users 50 --spawn-rate 10 --run-time 15m --headless GraphWebhookBurst DashboardReader
```

Soak test: the same command with `--users 10 --run-time 8h`, while you watch memory of `api` and
`worker`, Redis queue depth (`redis-cli llen webhooks`), and `cos_*` metrics on `/metrics`.

Chat (costs money; keep it small):

```bash
COS_LOAD_CHAT=1 COS_SESSION=... locust -f loadtest/locustfile.py --host ... \
  --users 3 --spawn-rate 1 --run-time 10m --headless ChatUser
```

## Graph throttling

Graph throttling behaviour (429 + `Retry-After`, per-mailbox concurrency) is covered by unit
tests in `backend/tests/test_graph_client.py`. In staging, also run a 90-day backfill for a busy
test mailbox and confirm in the logs that throttling backs off and the backfill completes.
