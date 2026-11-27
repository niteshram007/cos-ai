"""Schema v1 (Phase 0/1). Later phases add commitments, decisions, approvals, agent runs.

Every principal-owned row carries `principal_id` so row-level security can be enabled per
principal when the product serves more than one executive.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import get_settings
from app.db.base import Base, Timestamps, UUIDPk

EMBEDDING_DIM = get_settings().embedding_dim


class Principal(UUIDPk, Timestamps, Base):
    """An executive the agent serves (the CEO in Phase 1)."""

    __tablename__ = "principals"

    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    aad_object_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(256))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OAuthTokenCache(Timestamps, Base):
    """MSAL token cache for a principal, envelope-encrypted (see app.core.crypto)."""

    __tablename__ = "oauth_token_caches"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), primary_key=True
    )
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_version: Mapped[str] = mapped_column(String(32), nullable=False)


class GraphSubscription(Timestamps, Base):
    __tablename__ = "graph_subscriptions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # Graph subscription id
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)  # mail|calendar|teams_chat|...
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    change_types: Mapped[str] = mapped_column(String(64), nullable=False)
    client_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    last_notification_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_graph_subscriptions_expires_at", "expires_at"),)


class SyncState(Timestamps, Base):
    """Delta-query cursor and backfill checkpoint per principal + resource."""

    __tablename__ = "sync_states"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_key: Mapped[str] = mapped_column(Text, nullable=False)  # e.g. mailFolder id
    delta_link: Mapped[str | None] = mapped_column(Text)
    backfill_checkpoint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("principal_id", "source", "resource_key"),)


class Organization(UUIDPk, Timestamps, Base):
    __tablename__ = "organizations"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    domains: Mapped[list[str]] = mapped_column(ARRAY(String(253)), default=list, nullable=False)
    # customer | partner | investor | board | vendor | internal | unknown
    kind: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)


class Person(UUIDPk, Timestamps, Base):
    __tablename__ = "people"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    display_name: Mapped[str | None] = mapped_column(String(256))
    emails: Mapped[list[str]] = mapped_column(ARRAY(String(320)), default=list, nullable=False)
    aad_object_id: Mapped[str | None] = mapped_column(String(64))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="SET NULL")
    )
    title: Mapped[str | None] = mapped_column(String(256))
    relationship: Mapped[str | None] = mapped_column(String(64))  # board, direct_report, ...
    importance: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_provisional: Mapped[bool] = mapped_column(default=True, nullable=False)
    last_interaction_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_people_emails", "emails", postgresql_using="gin"),
        Index("ix_people_principal_aad", "principal_id", "aad_object_id"),
    )


class SourceItem(UUIDPk, Timestamps, Base):
    """Canonical normalised record for every email, event, chat/channel message, transcript and
    call record. Upserts are idempotent on (principal_id, source, external_id)."""

    __tablename__ = "source_items"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    thread_id: Mapped[str | None] = mapped_column(Text)
    author_person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="SET NULL")
    )
    participant_person_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list, nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # events
    subject: Mapped[str | None] = mapped_column(Text)
    body_text: Mapped[str | None] = mapped_column(Text)
    web_link: Mapped[str | None] = mapped_column(Text)
    raw_ref: Mapped[str | None] = mapped_column(Text)  # object-store key for the raw Graph JSON
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_deleted: Mapped[bool] = mapped_column(default=False, nullable=False)
    sensitivity: Mapped[str | None] = mapped_column(String(64))  # Purview label, if any
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)

    __table_args__ = (
        UniqueConstraint("principal_id", "source", "external_id"),
        Index("ix_source_items_principal_occurred", "principal_id", "occurred_at"),
        Index("ix_source_items_principal_source_occurred", "principal_id", "source", "occurred_at"),
        Index("ix_source_items_author", "author_person_id"),
        Index("ix_source_items_thread", "principal_id", "thread_id"),
        Index("ix_source_items_participants", "participant_person_ids", postgresql_using="gin"),
    )


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    source_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_items.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', coalesce(text, ''))", persisted=True)
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str | None] = mapped_column(String(128))
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("source_item_id", "chunk_index"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_principal", "principal_id"),
    )


class AuditLog(Base):
    """Append-only, hash-chained. UPDATE/DELETE are blocked by a trigger (see migration 0001)."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    principal_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)  # user|agent|system
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    target: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    __table_args__ = (Index("ix_audit_log_principal_ts", "principal_id", "ts"),)


class Conversation(UUIDPk, Timestamps, Base):
    """A chat thread between the principal and the agent."""

    __tablename__ = "conversations"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(String(256))

    __table_args__ = (Index("ix_conversations_principal_updated", "principal_id", "updated_at"),)


class ConversationMessage(Base):
    """One API-level message. `content` stores Claude content blocks exactly as returned (thinking
    blocks included) so the history can be replayed unchanged."""

    __tablename__ = "conversation_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant
    content: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    # Shown in the UI (user turns and final assistant text); tool-result turns are hidden.
    visible: Mapped[bool] = mapped_column(default=True, nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_conversation_messages_conv", "conversation_id", "id"),)
