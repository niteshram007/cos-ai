"""Connector SDK — the plug-in point for every data source (Microsoft first, internal tools later).

A connector declares the change-notification subscriptions it wants, the sync cursors it keeps,
and how to run one incremental sync round for a cursor. Notifications only *trigger* a sync
round; the delta query is the single path that reads data, which keeps webhook and reconciler
behaviour identical and makes missed notifications harmless.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Principal, SyncState

if TYPE_CHECKING:
    from app.connectors.microsoft.graph_client import GraphClient
    from app.ingestion.pipeline import IngestionPipeline


PersonRole = Literal["from", "to", "cc", "bcc", "organizer", "attendee", "speaker", "member"]


@dataclass(frozen=True)
class PersonRef:
    """A person mentioned by a source item. Mail/calendar give an email address; Teams gives
    an Entra (AAD) object id and sometimes an email. At least one of the two is needed."""

    email: str | None
    name: str | None
    role: PersonRole
    aad_id: str | None = None


@dataclass(frozen=True)
class SubscriptionSpec:
    resource: str
    change_types: str  # e.g. "created,updated,deleted"


@dataclass
class NormalizedItem:
    source: str
    external_id: str
    occurred_at: datetime
    ends_at: datetime | None = None
    thread_id: str | None = None
    subject: str | None = None
    body_text: str | None = None
    web_link: str | None = None
    people: list[PersonRef] = field(default_factory=list)
    is_deleted: bool = False
    sensitivity: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def author(self) -> PersonRef | None:
        return next((p for p in self.people if p.role in ("from", "organizer")), None)


@dataclass
class SyncContext:
    db: AsyncSession
    graph: GraphClient
    principal: Principal
    pipeline: IngestionPipeline


@dataclass
class SyncStats:
    upserted: int = 0
    deleted: int = 0
    unchanged: int = 0
    pages: int = 0
    completed: bool = True  # False when the round stopped early (resumes from checkpoint)

    def add(self, other: SyncStats) -> None:
        self.upserted += other.upserted
        self.deleted += other.deleted
        self.unchanged += other.unchanged
        self.pages += other.pages
        self.completed = self.completed and other.completed


class Connector(Protocol):
    source: ClassVar[str]

    def subscription_specs(self, principal: Principal) -> list[SubscriptionSpec]: ...

    async def ensure_sync_states(self, ctx: SyncContext) -> list[SyncState]:
        """Create the cursors this connector needs for the principal (idempotent)."""
        ...

    async def sync(self, ctx: SyncContext, state: SyncState) -> SyncStats:
        """Run one incremental round for a cursor: initial backfill on first run, resuming from
        a checkpoint after interruption, otherwise from the stored delta link. Commits per page."""
        ...


_REGISTRY: dict[str, Connector] = {}


def register(connector: Connector) -> Connector:
    _REGISTRY[connector.source] = connector
    return connector


def get_connector(source: str) -> Connector | None:
    return _REGISTRY.get(source)


def registered_connectors() -> list[Connector]:
    return list(_REGISTRY.values())
