"""Schema v1 (Phase 0/1). Later phases add commitments, decisions, approvals, agent runs.

Every principal-owned row carries `principal_id` so row-level security can be enabled per
principal when the product serves more than one executive.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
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
    # Mirrors the access grant's role at each sign-in and on admin changes: admin | member
    role: Mapped[str] = mapped_column(
        String(16), default="member", server_default="member", nullable=False
    )


class AccessGrant(UUIDPk, Timestamps, Base):
    """Who may use the application. One row per email; managed on the Admin page."""

    __tablename__ = "access_grants"

    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    role: Mapped[str] = mapped_column(String(16), default="member", nullable=False)
    # invited (never signed in) | active | suspended
    status: Mapped[str] = mapped_column(String(16), default="invited", nullable=False)
    # admin (invited on the Admin page) | config (ADMIN_EMAILS / ALLOWED_USER_EMAILS)
    source: Mapped[str] = mapped_column(String(16), default="admin", nullable=False)
    note: Mapped[str | None] = mapped_column(String(300))
    invited_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="SET NULL")
    )
    principal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="SET NULL")
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # scrypt hash (app.auth.passwords) when password sign-in is used; never returned by the API.
    password_hash: Mapped[str | None] = mapped_column(String(255))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Two-step verification (app.auth.mfa): the TOTP secret, envelope-encrypted; the last time
    # step accepted (codes are single use); SHA-256 hashes of unused recovery codes.
    mfa_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    mfa_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mfa_last_step: Mapped[int | None] = mapped_column(BigInteger)
    mfa_recovery: Mapped[list[str] | None] = mapped_column(JSONB)
    # The AI model this person's chat uses (app.agent.providers): "org" (the server's Claude
    # key), "anthropic" (Claude with this person's own key), "endpoint" (one of the
    # organisation's OpenAI-compatible endpoints, e.g. a locally hosted model) or "custom" (the
    # person's own endpoint, see ai_custom). Set by an admin (Admin → People); a person's own
    # choice in Settings becomes a request (ai_request) that an admin approves.
    ai_provider: Mapped[str] = mapped_column(
        String(16), default="org", server_default="org", nullable=False
    )
    ai_endpoint_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_endpoints.id", ondelete="SET NULL")
    )
    # This person's API key (Claude, or for the endpoint), envelope-encrypted; never returned.
    ai_api_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    ai_key_hint: Mapped[str | None] = mapped_column(String(8))  # last 4 characters, for display
    ai_set_by: Mapped[str | None] = mapped_column(String(8))  # admin | user
    # Provider "custom": the person's own OpenAI-compatible endpoint, approved by an admin:
    # {"base_url": ..., "model": ..., "tools": bool}.
    ai_custom: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # A change the person asked for in Settings, waiting for an admin (Admin → People):
    # {"provider", "endpoint_id", "base_url", "model", "tools", "has_key", "key_hint",
    #  "requested_at"}. Its key is kept apart, encrypted. Until approved, the admin's choice holds.
    ai_request: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ai_request_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    # Monthly AI limit on the organisation's key (app.agent.allowance): None = the organisation's
    # default, 0 = no limit, otherwise this person's limit in USD.
    ai_monthly_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))


class AllowanceTopup(Base):
    """Extra AI allowance for one person for one month only (granted by an admin)."""

    __tablename__ = "ai_allowance_topups"
    __table_args__ = (Index("ix_ai_allowance_topups_principal_month", "principal_id", "month"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    month: Mapped[date] = mapped_column(Date, nullable=False)  # first day of the month (UTC)
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(300))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="SET NULL")
    )
    request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UsageKept(Base):
    """AI usage that outlives what it was spent on (2026-12-21): when a chat is deleted, or a
    recording's meeting notes are dropped, their cost is kept here, totals only and without any
    content, so usage history and monthly limits don't go down. Deleting the person deletes these
    rows too (cascade)."""

    __tablename__ = "ai_usage_kept"
    __table_args__ = (Index("ix_ai_usage_kept_principal_day", "principal_id", "day"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # chat, meetings, ...
    model: Mapped[str | None] = mapped_column(String(128))
    day: Mapped[date] = mapped_column(Date, nullable=False)  # UTC day it was spent
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    org_key: Mapped[bool] = mapped_column(default=True, nullable=False)
    replies: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # What was deleted: "chat_deleted", "chat_retention", "meeting_notes_dropped", "restored".
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AllowanceRequest(Base):
    """A person asking for more AI allowance this month; an admin approves or declines."""

    __tablename__ = "ai_allowance_requests"
    __table_args__ = (
        Index("ix_ai_allowance_requests_status", "status", "created_at"),
        Index("ix_ai_allowance_requests_principal_month", "principal_id", "month"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    month: Mapped[date] = mapped_column(Date, nullable=False)
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    decision: Mapped[str | None] = mapped_column(String(16))  # topup | raise
    granted_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrgSetting(Base):
    """An organisation setting changed in the admin console (app.core.org_settings); it
    overrides the server configuration value of the same name."""

    __tablename__ = "org_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AIEndpoint(UUIDPk, Timestamps, Base):
    """An OpenAI-compatible chat endpoint the organisation offers (vLLM, Ollama, LM Studio, a
    hosted gateway, ...). Managed by admins on the Admin page; people pick one in Settings."""

    __tablename__ = "ai_endpoints"

    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    # Base URL up to /v1, e.g. http://10.0.0.5:8000/v1; chat goes to <base>/chat/completions.
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    # Shared key for the endpoint (optional; a person's own key wins), envelope-encrypted.
    api_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_hint: Mapped[str | None] = mapped_column(String(8))
    # Whether the model can call tools (function calling); without it chat answers from
    # what it is given and can't look up mail, calendar or documents.
    tools: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )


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


class Meeting(UUIDPk, Timestamps, Base):
    """A calendar event enriched with its Teams online meeting, transcript(s), prep pack and
    post-meeting digest. One row per calendar occurrence that needs meeting intelligence."""

    __tablename__ = "meetings"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    calendar_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("source_items.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    online_meeting_id: Mapped[str | None] = mapped_column(Text)
    # pending | available | none | error | not_online
    transcript_status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    transcript_item_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list, nullable=False
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    prep: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    prep_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    digest: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    digest_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_meetings_principal_status", "principal_id", "transcript_status"),)


class ItemInsight(Base):
    """LLM extraction + score for one source item (re-computed when its text changes)."""

    __tablename__ = "item_insights"

    source_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_items.id", ondelete="CASCADE"), primary_key=True
    )
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    summary: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(8), default="normal", nullable=False)
    category: Mapped[str | None] = mapped_column(String(32))
    needs_reply: Mapped[bool] = mapped_column(default=False, nullable=False)
    risk_flags: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list, nullable=False)
    score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    handled: Mapped[bool] = mapped_column(default=False, nullable=False)
    text_hash: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(64))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_item_insights_principal_score", "principal_id", "score"),)


class Commitment(UUIDPk, Timestamps, Base):
    """A promise involving the CEO: "i_owe" (the CEO promised) or "owed_to_me"."""

    __tablename__ = "commitments"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    source_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_items.id", ondelete="SET NULL")
    )
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL")
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)  # i_owe | owed_to_me
    counterparty_person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="SET NULL")
    )
    counterparty_name: Mapped[str | None] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False)
    origin: Mapped[str] = mapped_column(String(16), default="extracted", nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    user_edited: Mapped[bool] = mapped_column(default=False, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_commitments_principal_status_due", "principal_id", "status", "due_date"),
        Index("ix_commitments_source_item", "source_item_id"),
    )


class Decision(UUIDPk, Base):
    __tablename__ = "decisions"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    source_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_items.id", ondelete="CASCADE")
    )
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE")
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(256))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_decisions_principal_decided", "principal_id", "decided_at"),)


class Brief(UUIDPk, Base):
    __tablename__ = "briefs"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    brief_date: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="daily", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("principal_id", "brief_date", "kind"),)


class Notification(UUIDPk, Base):
    __tablename__ = "notifications"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(Text)
    item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("principal_id", "dedupe_key"),
        Index("ix_notifications_principal_created", "principal_id", "created_at"),
    )


class Approval(UUIDPk, Base):
    """An action proposed by the agent, waiting for (or decided by) the CEO."""

    __tablename__ = "approvals"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL")
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    original_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text)
    warnings: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, nullable=False)
    source_item_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list, nullable=False
    )
    # pending | executing | executed | failed | rejected | expired
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    reject_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_approvals_principal_status", "principal_id", "status", "created_at"),
    )


class Device(UUIDPk, Base):
    """A paired desktop, phone or watch. Authenticates with an Ed25519 key it holds."""

    __tablename__ = "devices"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # desktop | mobile | watch
    public_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    app_version: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_devices_principal_status", "principal_id", "status"),)


class Task(UUIDPk, Timestamps, Base):
    """A long-running, resumable unit of agent work (see app/tasks/state.py)."""

    __tablename__ = "tasks"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="created", nullable=False)
    origin: Mapped[str] = mapped_column(String(16), default="api", nullable=False)
    autonomy: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="SET NULL")
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL")
    )
    # The chat conversation the task was started from; the agent reports back into it.
    origin_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL")
    )
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    budget: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    paused_reason: Mapped[str | None] = mapped_column(String(200))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_tasks_principal_state", "principal_id", "state", "updated_at"),)


class TaskStep(Base):
    __tablename__ = "task_steps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    index: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # plan|tool|message|approval
    tool: Mapped[str | None] = mapped_column(String(64))
    input: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    device_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_task_steps_task_index", "task_id", "index"),)


class TaskEvent(Base):
    """Append-only history of a task: transitions, tool calls, progress, approvals."""

    __tablename__ = "task_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    principal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    type: Mapped[str] = mapped_column(String(48), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_task_events_task_id", "task_id", "id"),)


class KnowledgeFact(UUIDPk, Timestamps, Base):
    """Long-term memory: something durable the agent learned about the principal (a preference,
    a person, a project, a goal). Shown to the agent on every turn; editable on the Memory page."""

    __tablename__ = "knowledge_facts"
    __table_args__ = (Index("ix_knowledge_facts_principal", "principal_id", "updated_at"),)

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    # preference | person | project | goal | fact
    category: Mapped[str] = mapped_column(String(16), default="fact", nullable=False)
    content: Mapped[str] = mapped_column(String(500), nullable=False)
    # agent (learned in conversation) | user (added on the Memory page)
    source: Mapped[str] = mapped_column(String(8), default="agent", nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL")
    )
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Document(UUIDPk, Timestamps, Base):
    """An uploaded file in the principal's library. The file lives on disk (DOCUMENTS_DIR);
    extracted text powers search and lets the agent read it in any conversation or task."""

    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_principal", "principal_id", "created_at"),)

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    media_type: Mapped[str] = mapped_column(String(127), nullable=False)
    # pdf | docx | xlsx | text | image
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    text: Mapped[str | None] = mapped_column(Text)
    text_chars: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages: Mapped[int | None] = mapped_column(Integer)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL")
    )


class Report(UUIDPk, Base):
    """A daily analysis report (9 AM "morning", 4 PM "afternoon", or generated on request):
    what got done since the last report and what is still pending."""

    __tablename__ = "reports"
    __table_args__ = (
        Index("ix_reports_principal", "principal_id", "created_at"),
        UniqueConstraint("principal_id", "kind", "slot_date", name="uq_reports_slot"),
    )

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    # morning | afternoon | manual
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    # Local calendar date of a scheduled slot (one morning + one afternoon report per day);
    # NULL for manual reports.
    slot_date: Mapped[date | None] = mapped_column(Date)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    markdown: Mapped[str] = mapped_column(Text, nullable=False)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    model: Mapped[str | None] = mapped_column(String(64))
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Recording(UUIDPk, Timestamps, Base):
    """A conversation recorded by the desktop app (or uploaded as a file). The audio is stored as
    sealed chunks under DOCUMENTS_DIR/recordings/<id>/ (see app.recordings.service); the
    transcription worker turns it into a `transcript` item linked to a Meeting: the calendar event
    it overlaps, or an `adhoc_meeting` item it creates for an unscheduled conversation."""

    __tablename__ = "recordings"
    __table_args__ = (Index("ix_recordings_principal", "principal_id", "started_at"),)

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="SET NULL")
    )
    # desktop | upload
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    # Uploads: the original file's media type (for playback). Desktop: audio/wav when served.
    media_type: Mapped[str | None] = mapped_column(String(127))
    # recording | uploaded | transcribing | done | failed | deleted
    status: Mapped[str] = mapped_column(String(16), default="recording", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 16-bit little-endian PCM. Desktop recordings have 2 channels: 0 = this computer's microphone
    # (the person recording), 1 = system audio (everyone else on the call).
    sample_rate: Mapped[int] = mapped_column(Integer, default=16_000, nullable=False)
    channels: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    chunks: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list, nullable=False)
    expected_chunks: Mapped[int | None] = mapped_column(Integer)
    bytes_received: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL")
    )
    transcript_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_items.id", ondelete="SET NULL")
    )
    error: Mapped[str | None] = mapped_column(Text)
    audio_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecordingWindow(Base):
    """Speech-to-text of one stretch of a desktop recording, done while the meeting was still
    being recorded (app.recordings.service.transcribe_live). Windows tile the audio from frame 0
    without gaps; on completion only the audio after the last one is transcribed. Deleted with
    the recording, when its transcript is stored, and when its audio is purged."""

    __tablename__ = "recording_windows"

    recording_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recordings.id", ondelete="CASCADE"), primary_key=True
    )
    # Sample frames (16 kHz) from the start of the recording: [start_frame, end_frame).
    start_frame: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    end_frame: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # [[start_seconds, end_seconds, text], ...], seconds from the start of the recording.
    segments: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    model: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MeetingShare(UUIDPk, Base):
    """A meeting report the owner shared with a colleague who attended the meeting. The
    grantee sees a read-only report (digest, and the transcript if included) under "Shared
    with me"; never the audio or the owner's prep notes. Revoking keeps the row for audit."""

    __tablename__ = "meeting_shares"
    __table_args__ = (
        UniqueConstraint("meeting_id", "grantee_email", name="uq_meeting_shares_grantee"),
        Index("ix_meeting_shares_grantee", "grantee_email"),
    )

    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False
    )
    owner_principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    grantee_email: Mapped[str] = mapped_column(String(320), nullable=False)
    include_transcript: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApiToken(UUIDPk, Base):
    """A personal access token for the read-only external API and the MCP server. Only the
    SHA-256 of the token is stored; the token itself is shown once, at creation."""

    __tablename__ = "api_tokens"
    __table_args__ = (Index("ix_api_tokens_principal", "principal_id"),)

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # "read" (digests, commitments, search) and optionally "transcripts" (full transcript text)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Webhook(UUIDPk, Base):
    """An outbound webhook: COS AI posts an event (meeting notes ready, weekly digest) to the
    URL, signed with HMAC-SHA256. Off unless OUTBOUND_WEBHOOKS_ENABLED (data leaves the
    server). The signing secret is envelope-encrypted."""

    __tablename__ = "webhooks"
    __table_args__ = (Index("ix_webhooks_principal", "principal_id"),)

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # The URL is a credential for Slack (its path is the secret): stored sealed, cleared on
    # delete; only the host is kept in clear for display and audit.
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    url_sealed: Mapped[bytes | None] = mapped_column(LargeBinary)
    # json (signed JSON event) | slack (Slack incoming-webhook message)
    format: Mapped[str] = mapped_column(String(16), default="json", nullable=False)
    events: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list, nullable=False)
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(64))


class AwarenessEvent(Base):
    """Something the assistant noticed (app.mind.senses): a change in tasks, approvals,
    commitments, meetings, mail, documents or devices, scored for how much it matters."""

    __tablename__ = "awareness_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    salience: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    # Each distinct happening is noticed once (e.g. "task:<id>:failed:1").
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Set once the thought loop has considered it (or decided it isn't worth a thought).
    appraised_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What it is about, as "kind:id" references ("person:<uuid>", "task:<uuid>", "name:ravi",
    # ...). Events that share a reference belong to the same situation (app.mind.situations).
    refs: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)

    __table_args__ = (
        UniqueConstraint("principal_id", "dedupe_key", name="uq_awareness_events_dedupe"),
        Index("ix_awareness_events_principal", "principal_id", "id"),
    )


class Thought(UUIDPk, Base):
    """A short reflection from the background mind loop (app.mind.loop), shown on the Mind
    page and, for the most recent ones, in the chat agent's situation block."""

    __tablename__ = "thoughts"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # observation|intention|concern|question
    text: Mapped[str] = mapped_column(Text, nullable=False)
    salience: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    event_ids: Mapped[list[int]] = mapped_column(JSONB, default=list, nullable=False)
    surfaced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    model: Mapped[str | None] = mapped_column(String(64))
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # rules: written by the reasoner (app.mind.reasoner), no model; model: by the light model.
    source: Mapped[str] = mapped_column(String(8), default="model", nullable=False)
    rule: Mapped[str | None] = mapped_column(String(48))
    # The same rule about the same things is not repeated within a day (see the reasoner).
    rule_key: Mapped[str | None] = mapped_column(String(200))
    confidence: Mapped[float | None] = mapped_column(Float)
    situation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("situations.id", ondelete="SET NULL")
    )
    # What became of it (app.mind.feedback): dismissed | acted | opened | ignored | merged.
    outcome: Mapped[str | None] = mapped_column(String(12))
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why it was thought: the situation, focus factors and salience adjustments ("why" view).
    why: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)

    __table_args__ = (Index("ix_thoughts_principal_created", "principal_id", "created_at"),)


class Situation(UUIDPk, Base):
    """Live events bound together because they share a person, organisation, task, meeting or
    thread (app.mind.situations): "everything about Ravi right now". Rebuilt every pulse;
    closed once none of its events is live any more."""

    __tablename__ = "situations"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    refs: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    event_ids: Mapped[list[int]] = mapped_column(JSONB, default=list, nullable=False)
    kinds: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    salience: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False)  # open|closed
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Focus (app.mind.focus): 1..FOCUS_SLOTS while in focus, else None (background).
    focus_rank: Mapped[int | None] = mapped_column(Integer)
    focus_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    focused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    why: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)

    __table_args__ = (Index("ix_situations_principal_status", "principal_id", "status"),)


class MindBelief(UUIDPk, Base):
    """What the mind has learned about one person (app.mind.beliefs, app.mind.feedback):
    kind "baseline" (what is normal: mail by hour, how long approvals and tasks take, how often
    a brief or prep happens) or "rule" (how useful a rule's notes have been)."""

    __tablename__ = "mind_beliefs"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("principal_id", "kind", "key", name="uq_mind_beliefs_key"),)


class Intention(UUIDPk, Base):
    """Something the assistant has undertaken to do later (app.mind.intentions): remind the
    person at a time, or watch for something and tell them when it appears, optionally starting
    background work then. Made from chat (`make_promise`) or by the mind loop for itself."""

    __tablename__ = "intentions"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # reminder | watch | self_check
    text: Mapped[str] = mapped_column(Text, nullable=False)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    watch_terms: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    task_goal: Mapped[str | None] = mapped_column(Text)  # background work to start when it fires
    origin: Mapped[str] = mapped_column(String(16), nullable=False)  # chat | mind
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False)
    result: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_intentions_principal_status", "principal_id", "status"),)


class Episode(UUIDPk, Base):
    """Something that happened, remembered (app.mind.reflection): a meeting, a conversation or a
    finished task, summarised by the nightly reflection. Recalled before meetings with the same
    people and from chat (`recall_memory`)."""

    __tablename__ = "episodes"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)  # the person's local date
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # meeting|conversation|task
    # What it is a memory of, e.g. "meeting:<calendar item id>"; one episode per thing.
    source: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    # person:/name:/org: references, as on awareness events, for recall by who was involved.
    refs: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    people: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model: Mapped[str | None] = mapped_column(String(64))  # None: summarised by plain code
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("principal_id", "source", name="uq_episodes_source"),
        Index("ix_episodes_principal_occurred", "principal_id", "occurred_at"),
        Index("ix_episodes_refs", "refs", postgresql_using="gin"),
    )


class Reflection(UUIDPk, Base):
    """The mind's diary: one entry per person per local day (app.mind.reflection). Holds the
    day's summary, what it learned (lessons) and how it tunes itself (quieter rules)."""

    __tablename__ = "reflections"

    principal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    lessons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)
    tuning: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    # False while the day is still going (a "reflect now"); the nightly pass completes it.
    complete: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    model: Mapped[str | None] = mapped_column(String(64))
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("principal_id", "day", name="uq_reflections_day"),)
