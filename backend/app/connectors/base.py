"""Connector SDK — the plug-in point for every data source (Microsoft first, internal tools later).

A connector knows how to (1) declare the change-notification subscriptions it needs, (2) turn a
notification into fetched, normalised items, and (3) run delta sync / backfill for correctness.
Phase 1 implements the Microsoft mail and calendar connectors against this interface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import GraphSubscription, Principal, SyncState


@dataclass(frozen=True)
class SubscriptionSpec:
    resource: str
    change_types: str  # e.g. "created,updated,deleted"


@dataclass
class NormalizedItem:
    source: str
    external_id: str
    occurred_at: datetime
    thread_id: str | None = None
    subject: str | None = None
    body_text: str | None = None
    web_link: str | None = None
    author_email: str | None = None
    participant_emails: list[str] = field(default_factory=list)
    is_deleted: bool = False
    raw: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SyncResult:
    items: list[NormalizedItem]
    delta_link: str | None


class Connector(Protocol):
    source: ClassVar[str]

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]: ...

    async def handle_notification(
        self,
        db: AsyncSession,
        principal: Principal,
        subscription: GraphSubscription,
        change_type: str,
        resource: str,
    ) -> list[NormalizedItem]: ...

    async def delta_sync(
        self, db: AsyncSession, principal: Principal, state: SyncState
    ) -> SyncResult: ...


_REGISTRY: dict[str, Connector] = {}


def register(connector: Connector) -> Connector:
    _REGISTRY[connector.source] = connector
    return connector


def get_connector(source: str) -> Connector | None:
    return _REGISTRY.get(source)


def registered_connectors() -> list[Connector]:
    return list(_REGISTRY.values())
