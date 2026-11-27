"""Graph change-notification intake. Runs in the HTTP request path, so it must stay fast:
verify, de-duplicate, enqueue, return. No Graph calls here — workers re-fetch the resource."""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import GraphSubscription

log = logging.getLogger(__name__)

# (task_name, kwargs, countdown_seconds) -> None
Enqueue = Callable[[str, dict[str, Any], int], Awaitable[None]]

TASK_PROCESS_NOTIFICATION = "graph.process_notification"
TASK_LIFECYCLE = "graph.lifecycle"
LIFECYCLE_EVENTS = {"reauthorizationRequired", "subscriptionRemoved", "missed"}

_CLIENT_STATE_CACHE_SECONDS = 3600


def hash_client_state(client_state: str) -> str:
    return hashlib.sha256(client_state.encode()).hexdigest()


class ClientStateVerifier:
    """Checks a notification's clientState against the stored hash. Redis-cached so the webhook
    rarely touches Postgres."""

    def __init__(self, redis: Redis, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._redis = redis
        self._sessionmaker = sessionmaker

    @staticmethod
    def cache_key(subscription_id: str) -> str:
        return f"graphsub:{subscription_id}:cs"

    async def expected_hash(self, subscription_id: str) -> str | None:
        cached = await self._redis.get(self.cache_key(subscription_id))
        if cached is not None:
            return str(cached) or None
        async with self._sessionmaker() as db:
            stored = await db.scalar(
                select(GraphSubscription.client_state_hash).where(
                    GraphSubscription.id == subscription_id, GraphSubscription.status == "active"
                )
            )
        # Cache misses too (as ""), briefly, so forged ids cannot hammer the database.
        await self._redis.set(
            self.cache_key(subscription_id),
            stored or "",
            ex=_CLIENT_STATE_CACHE_SECONDS if stored else 60,
        )
        return stored

    async def verify(self, subscription_id: str, client_state: str | None) -> bool:
        if not subscription_id or not client_state:
            return False
        expected = await self.expected_hash(subscription_id)
        if not expected:
            return False
        return hmac.compare_digest(expected, hash_client_state(client_state))


@dataclass
class IntakeResult:
    accepted: int = 0
    duplicates: int = 0
    rejected: int = 0


class NotificationIntake:
    def __init__(
        self,
        *,
        redis: Redis,
        verifier: ClientStateVerifier,
        enqueue: Enqueue,
        tenant_id: str,
        dedupe_seconds: int,
    ) -> None:
        self._redis = redis
        self._verifier = verifier
        self._enqueue = enqueue
        self._tenant_id = tenant_id
        self._dedupe_seconds = dedupe_seconds

    def _tenant_ok(self, n: dict[str, Any]) -> bool:
        return not self._tenant_id or n.get("tenantId") == self._tenant_id

    async def handle_changes(self, body: dict[str, Any]) -> IntakeResult:
        result = IntakeResult()
        for n in body.get("value", []):
            sub_id = str(n.get("subscriptionId", ""))
            if not self._tenant_ok(n) or not await self._verifier.verify(
                sub_id, n.get("clientState")
            ):
                result.rejected += 1
                log.warning("graph notification rejected", extra={"subscription_id": sub_id})
                continue
            resource = str(n.get("resource", ""))
            change_type = str(n.get("changeType", ""))
            resource_id = str((n.get("resourceData") or {}).get("id", ""))
            # Coalesce bursts: the first notification in a window schedules a fetch that runs
            # after the window closes, so it observes every change the window absorbed.
            key = (
                "graphnotif:"
                + hashlib.sha256(
                    f"{sub_id}|{resource}|{change_type}|{resource_id}".encode()
                ).hexdigest()
            )
            if not await self._redis.set(key, "1", nx=True, ex=self._dedupe_seconds):
                result.duplicates += 1
                continue
            await self._enqueue(
                TASK_PROCESS_NOTIFICATION,
                {
                    "subscription_id": sub_id,
                    "change_type": change_type,
                    "resource": resource,
                    "resource_id": resource_id,
                },
                self._dedupe_seconds,
            )
            result.accepted += 1
        return result

    async def handle_lifecycle(self, body: dict[str, Any]) -> IntakeResult:
        result = IntakeResult()
        for n in body.get("value", []):
            sub_id = str(n.get("subscriptionId", ""))
            event = n.get("lifecycleEvent")
            if (
                event not in LIFECYCLE_EVENTS
                or not self._tenant_ok(n)
                or not await self._verifier.verify(sub_id, n.get("clientState"))
            ):
                result.rejected += 1
                log.warning("graph lifecycle event rejected", extra={"subscription_id": sub_id})
                continue
            await self._enqueue(TASK_LIFECYCLE, {"subscription_id": sub_id, "event": event}, 0)
            result.accepted += 1
        return result
