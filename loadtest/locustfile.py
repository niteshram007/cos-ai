"""Load and soak tests for the AI Chief of Staff API (run against staging, never production).

    pip install locust
    COS_SESSION=<cos_session cookie of a staging test user> \
    COS_SUBSCRIPTION_ID=<id of a staging graph_subscriptions row> \
    COS_CLIENT_STATE=<that subscription's clientState> \
    COS_TENANT_ID=<tenant id> \
    locust -f loadtest/locustfile.py --host https://cos-staging.example.com

User classes (pick with `--class-picker` in the UI or list them on the command line):
- GraphWebhookBurst: Microsoft Graph delivering change notifications in bursts, plus the
  subscription validation handshake. Notifications with a wrong clientState are mixed in to
  exercise the rejection path. Requires COS_SUBSCRIPTION_ID / COS_CLIENT_STATE for accepted ones.
- DashboardReader: the CEO's dashboard polling read endpoints with a session cookie.
- ChatUser (opt-in, COS_LOAD_CHAT=1): one chat question per minute. Each request calls Claude and
  costs money; keep users low.
"""

from __future__ import annotations

import json
import os
import random
import uuid

from locust import HttpUser, between, constant_pacing, events, task

SESSION = os.environ.get("COS_SESSION", "")
SUBSCRIPTION_ID = os.environ.get("COS_SUBSCRIPTION_ID", "")
CLIENT_STATE = os.environ.get("COS_CLIENT_STATE", "")
TENANT_ID = os.environ.get("COS_TENANT_ID", "")
LOAD_CHAT = os.environ.get("COS_LOAD_CHAT") == "1"


@events.test_start.add_listener
def _check_env(environment, **_: object) -> None:
    missing = [n for n, v in {"COS_SESSION": SESSION}.items() if not v]
    if missing:
        print(f"[locust] {missing} unset: DashboardReader/ChatUser requests will get 401s")
    if not (SUBSCRIPTION_ID and CLIENT_STATE):
        print("[locust] no subscription configured: webhook notifications will all be rejected (still 202)")


def _notification(valid: bool) -> dict:
    message_id = f"AAMk{uuid.uuid4().hex}"
    return {
        "subscriptionId": SUBSCRIPTION_ID or str(uuid.uuid4()),
        "clientState": CLIENT_STATE if valid else "forged-state",
        "changeType": random.choice(["created", "updated"]),  # noqa: S311
        "resource": f"Users/x/Messages/{message_id}",
        "resourceData": {"id": message_id},
        "tenantId": TENANT_ID,
    }


class GraphWebhookBurst(HttpUser):
    """Graph batches up to ~100 notifications per POST and retries slow endpoints; the endpoint
    must answer 202 quickly (target p99 < 1s) under bursts."""

    wait_time = between(0.05, 0.5)

    @task(10)
    def notifications(self) -> None:
        batch = [_notification(valid=random.random() < 0.9) for _ in range(random.randint(1, 20))]  # noqa: S311
        with self.client.post(
            "/api/v1/webhooks/graph",
            data=json.dumps({"value": batch}),
            headers={"Content-Type": "application/json"},
            name="webhook: notifications",
            catch_response=True,
        ) as r:
            if r.status_code != 202:
                r.failure(f"expected 202, got {r.status_code}")
            elif r.elapsed.total_seconds() > 3:
                r.failure("slower than Graph's 3s budget")

    @task(1)
    def validation(self) -> None:
        token = uuid.uuid4().hex
        with self.client.post(
            f"/api/v1/webhooks/graph?validationToken={token}",
            name="webhook: validation",
            catch_response=True,
        ) as r:
            if r.status_code != 200 or r.text != token:
                r.failure("validation token not echoed")


class DashboardReader(HttpUser):
    wait_time = between(1, 5)

    def on_start(self) -> None:
        if SESSION:
            self.client.cookies.set("cos_session", SESSION)

    @task(3)
    def today(self) -> None:
        self.client.get("/api/v1/calendar/day", name="calendar/day")
        self.client.get("/api/v1/mail/recent?limit=8", name="mail/recent")

    @task(2)
    def search(self) -> None:
        q = random.choice(["budget", "renewal pricing", "board deck", "hiring plan", "QBR"])  # noqa: S311
        self.client.get(f"/api/v1/search?q={q}", name="search")

    @task(1)
    def sources(self) -> None:
        self.client.get("/api/v1/sources", name="sources")

    @task(1)
    def me(self) -> None:
        self.client.get("/api/v1/auth/me", name="auth/me")


class ChatUser(HttpUser):
    """Opt-in: every request is a real Claude call."""

    wait_time = constant_pacing(60)
    abstract = not LOAD_CHAT  # excluded unless COS_LOAD_CHAT=1
    csrf = ""

    def on_start(self) -> None:
        if SESSION:
            self.client.cookies.set("cos_session", SESSION)
            r = self.client.get("/api/v1/auth/me", name="auth/me")
            if r.ok:
                self.csrf = r.json().get("csrf_token", "")

    @task
    def ask(self) -> None:
        with self.client.post(
            "/api/v1/chat",
            json={"message": "What's on my calendar today?"},
            headers={"X-CSRF-Token": self.csrf},
            name="chat (stream)",
            stream=True,
            catch_response=True,
        ) as r:
            body = r.content.decode(errors="replace")
            if r.status_code != 200 or "event: done" not in body:
                r.failure(f"chat did not complete (status {r.status_code})")
