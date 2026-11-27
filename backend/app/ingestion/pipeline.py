"""Normalised items → source_items + people + chunks; embeddings are filled asynchronously.

Idempotent: items are keyed by (principal, source, external_id) and skipped when their content
hash is unchanged, so replays (webhook retries, delta restarts) cost nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.base import NormalizedItem, SyncStats
from app.db.models import Chunk, Principal, SourceItem
from app.ingestion.chunking import chunk_item
from app.ingestion.embeddings import Embedder
from app.intelligence.entities import EntityResolver, ref_key, touch_last_interaction

log = logging.getLogger(__name__)

# Called with source_item ids whose chunks need embeddings, after the transaction commits.
EmbedEnqueue = Callable[[uuid.UUID, list[uuid.UUID]], Awaitable[None]]


def text_hash(chunks: list[str]) -> str:
    return hashlib.sha256("\x1e".join(chunks).encode()).hexdigest()


def content_hash(item: NormalizedItem) -> str:
    payload: dict[str, Any] = {
        "subject": item.subject,
        "body": item.body_text,
        "occurred_at": item.occurred_at.isoformat(),
        "ends_at": item.ends_at.isoformat() if item.ends_at else None,
        "thread": item.thread_id,
        "link": item.web_link,
        "people": sorted(((p.email or "").lower(), p.aad_id or "", p.role) for p in item.people),
        "deleted": item.is_deleted,
        "sensitivity": item.sensitivity,
        "extra": item.extra,
    }
    raw = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class IngestionPipeline:
    def __init__(
        self,
        db: AsyncSession,
        principal: Principal,
        *,
        internal_domains: list[str],
        enqueue_embedding: EmbedEnqueue | None,
    ) -> None:
        self._db = db
        self._principal = principal
        self._resolver = EntityResolver(db, principal, internal_domains)
        self._enqueue = enqueue_embedding
        self._pending: list[uuid.UUID] = []

    async def upsert(self, items: list[NormalizedItem]) -> SyncStats:
        stats = SyncStats()
        if not items:
            return stats
        by_key = {(i.source, i.external_id): i for i in items}  # last write wins within a page
        items = list(by_key.values())
        hashes = {(i.source, i.external_id): content_hash(i) for i in items}
        rows = await self._db.execute(
            select(
                SourceItem.source,
                SourceItem.external_id,
                SourceItem.content_hash,
                SourceItem.extra["text_hash"].astext,
            ).where(
                SourceItem.principal_id == self._principal.id,
                SourceItem.external_id.in_([i.external_id for i in items]),
            )
        )
        existing: dict[tuple[str, str], str] = {}
        existing_text: dict[tuple[str, str], str | None] = {}
        for source, external_id, full_hash, old_text_hash in rows:
            existing[(source, external_id)] = full_hash
            existing_text[(source, external_id)] = old_text_hash
        changed = [
            i
            for i in items
            if existing.get((i.source, i.external_id)) != hashes[(i.source, i.external_id)]
        ]
        stats.unchanged = len(items) - len(changed)
        if not changed:
            return stats

        people = await self._resolver.resolve(p for i in changed for p in i.people)
        now = datetime.now(timezone.utc)
        for item in changed:
            key = (item.source, item.external_id)
            chunks = [] if item.is_deleted else chunk_item(item)
            new_text_hash = text_hash(chunks)
            # Flags like is_read change often; only re-chunk/re-embed when the text changed.
            rechunk = existing_text.get(key) != new_text_hash
            author = item.author
            author_key = ref_key(author) if author else None
            author_id = people.get(author_key) if author_key else None
            participant_ids = sorted(
                {people[k] for p in item.people if (k := ref_key(p)) and k in people},
                key=str,
            )
            values = {
                "principal_id": self._principal.id,
                "source": item.source,
                "external_id": item.external_id,
                "thread_id": item.thread_id,
                "author_person_id": author_id,
                "participant_person_ids": participant_ids,
                "occurred_at": item.occurred_at,
                "ends_at": item.ends_at,
                "subject": item.subject,
                "body_text": item.body_text,
                "web_link": item.web_link,
                "content_hash": hashes[(item.source, item.external_id)],
                "is_deleted": item.is_deleted,
                "sensitivity": item.sensitivity,
                "extra": {**item.extra, "text_hash": new_text_hash},
            }
            ins = insert(SourceItem).values(**values)
            stmt = ins.on_conflict_do_update(
                index_elements=[SourceItem.principal_id, SourceItem.source, SourceItem.external_id],
                set_={
                    k: ins.excluded[k]
                    for k in values
                    if k not in ("principal_id", "source", "external_id")
                },
            ).returning(SourceItem.id)
            item_id = (await self._db.execute(stmt)).scalar_one()

            if rechunk:
                await self._db.execute(delete(Chunk).where(Chunk.source_item_id == item_id))
            if rechunk and not item.is_deleted:
                for idx, text in enumerate(chunks):
                    self._db.add(
                        Chunk(
                            principal_id=self._principal.id,
                            source_item_id=item_id,
                            chunk_index=idx,
                            text=text,
                        )
                    )
                self._pending.append(item_id)
            if item.occurred_at <= now:
                await touch_last_interaction(self._db, participant_ids, item.occurred_at)
        await self._db.flush()
        stats.upserted = len(changed)
        return stats

    async def mark_deleted(self, source: str, external_ids: list[str]) -> int:
        if not external_ids:
            return 0
        ids = list(
            await self._db.scalars(
                update(SourceItem)
                .where(
                    SourceItem.principal_id == self._principal.id,
                    SourceItem.source == source,
                    SourceItem.external_id.in_(external_ids),
                    SourceItem.is_deleted.is_(False),
                )
                .values(is_deleted=True, body_text=None)
                .returning(SourceItem.id)
            )
        )
        if ids:
            await self._db.execute(delete(Chunk).where(Chunk.source_item_id.in_(ids)))
        return len(ids)

    async def commit(self) -> None:
        """Commit the page, then hand changed items to the embedding queue."""
        await self._db.commit()
        pending, self._pending = self._pending, []
        if pending and self._enqueue is not None:
            await self._enqueue(self._principal.id, pending)


async def embed_pending_chunks(
    db: AsyncSession, embedder: Embedder, source_item_ids: list[uuid.UUID]
) -> int:
    chunks = list(
        await db.scalars(
            select(Chunk)
            .where(Chunk.source_item_id.in_(source_item_ids), Chunk.embedding.is_(None))
            .order_by(Chunk.id)
        )
    )
    if not chunks:
        return 0
    vectors = await embedder.embed([c.text for c in chunks], input_type="document")
    for chunk, vector in zip(chunks, vectors, strict=True):
        chunk.embedding = vector
        chunk.embedding_model = embedder.model
    await db.commit()
    return len(chunks)
