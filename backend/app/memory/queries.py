"""Read access to executive memory: hybrid search, calendar, mail, threads, people.

Every query is scoped by principal_id and excludes deleted items. These functions back both the
dashboard API and the agent's tools.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Select, and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Chunk, Organization, Person, SourceItem
from app.ingestion.embeddings import Embedder

RRF_K = 60
SNIPPET_CHARS = 700


@dataclass
class SearchFilters:
    since: datetime | None = None
    until: datetime | None = None
    sources: list[str] | None = None
    person_ids: list[uuid.UUID] | None = None


_STAMP = re.compile(r"\[((?:\d+:)?\d{1,2}:\d{2})\]")


def transcript_moment(text: str | None) -> int | None:
    """Seconds of the first "[mm:ss]" / "[h:mm:ss]" timestamp in a transcript excerpt."""
    m = _STAMP.search(text or "")
    if not m:
        return None
    total = 0
    for part in m.group(1).split(":"):
        total = total * 60 + int(part)
    return total


def app_link(
    source: str, item_id: uuid.UUID, extra: dict[str, Any] | None, snippet: str | None = None
) -> str | None:
    """Where an item opens inside the app: a meeting page, at the cited moment for transcripts."""
    if source == "transcript" and (extra or {}).get("calendar_item_id"):
        link = f"/app/meetings/{extra['calendar_item_id']}"  # type: ignore[index]
        moment = transcript_moment(snippet)
        return f"{link}#t={moment}" if moment is not None else link
    if source in ("calendar", "adhoc_meeting"):
        return f"/app/meetings/{item_id}"
    return None


@dataclass
class ItemSummary:
    id: uuid.UUID
    source: str
    subject: str | None
    occurred_at: datetime
    ends_at: datetime | None
    web_link: str | None
    author: str | None
    author_email: str | None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "source": self.source,
            "subject": self.subject,
            "occurred_at": self.occurred_at.isoformat(),
            "ends_at": self.ends_at.isoformat() if self.ends_at else None,
            "web_link": self.web_link,
            "app_link": app_link(self.source, self.id, self.extra),
            "author": self.author,
            "author_email": self.author_email,
        }


@dataclass
class SearchHit:
    item: ItemSummary
    snippet: str
    score: float


def _item_filters(stmt: Select, principal_id: uuid.UUID, f: SearchFilters) -> Select:
    stmt = stmt.where(SourceItem.principal_id == principal_id, SourceItem.is_deleted.is_(False))
    if f.since:
        stmt = stmt.where(SourceItem.occurred_at >= f.since)
    if f.until:
        stmt = stmt.where(SourceItem.occurred_at < f.until)
    if f.sources:
        stmt = stmt.where(SourceItem.source.in_(f.sources))
    if f.person_ids:
        stmt = stmt.where(
            or_(
                SourceItem.author_person_id.in_(f.person_ids),
                SourceItem.participant_person_ids.overlap(f.person_ids),  # type: ignore[attr-defined]
            )
        )
    return stmt


async def _summaries(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, ItemSummary]:
    if not ids:
        return {}
    author = aliased(Person)
    rows = await db.execute(
        select(SourceItem, author.display_name, author.emails)
        .outerjoin(author, author.id == SourceItem.author_person_id)
        .where(SourceItem.id.in_(ids))
    )
    out: dict[uuid.UUID, ItemSummary] = {}
    for item, name, emails in rows:
        out[item.id] = ItemSummary(
            id=item.id,
            source=item.source,
            subject=item.subject,
            occurred_at=item.occurred_at,
            ends_at=item.ends_at,
            web_link=item.web_link,
            author=name or (emails[0] if emails else None),
            author_email=emails[0] if emails else None,
            extra={k: v for k, v in item.extra.items() if k != "text_hash"},
        )
    return out


async def hybrid_search(
    db: AsyncSession,
    principal_id: uuid.UUID,
    query: str,
    *,
    embedder: Embedder | None,
    filters: SearchFilters | None = None,
    limit: int = 10,
    candidates: int = 50,
) -> list[SearchHit]:
    """Full-text + vector search fused with reciprocal-rank fusion, best chunk per item.
    With an empty query, returns the most recent items matching the filters."""
    f = filters or SearchFilters()
    query = query.strip()
    if not query:
        stmt = _item_filters(select(SourceItem.id), principal_id, f)
        ids = list(await db.scalars(stmt.order_by(SourceItem.occurred_at.desc()).limit(limit)))
        items = await _summaries(db, ids)
        return [
            SearchHit(item=items[i], snippet=items[i].extra.get("preview") or "", score=0.0)
            for i in ids
        ]

    ranked: dict[int, float] = {}
    chunk_item: dict[int, uuid.UUID] = {}

    tsq = func.websearch_to_tsquery("english", query)
    fts = _item_filters(
        select(Chunk.id, Chunk.source_item_id).join(
            SourceItem, SourceItem.id == Chunk.source_item_id
        ),
        principal_id,
        f,
    ).where(Chunk.tsv.op("@@")(tsq))
    fts = fts.order_by(func.ts_rank_cd(Chunk.tsv, tsq).desc()).limit(candidates)
    for rank, (chunk_id, item_id) in enumerate(await db.execute(fts)):
        ranked[chunk_id] = ranked.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
        chunk_item[chunk_id] = item_id

    if embedder is not None:
        [vector] = await embedder.embed([query], input_type="query")
        await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
        vec = _item_filters(
            select(Chunk.id, Chunk.source_item_id).join(
                SourceItem, SourceItem.id == Chunk.source_item_id
            ),
            principal_id,
            f,
        ).where(Chunk.embedding.is_not(None))
        vec = vec.order_by(Chunk.embedding.cosine_distance(vector)).limit(candidates)  # type: ignore[union-attr]
        for rank, (chunk_id, item_id) in enumerate(await db.execute(vec)):
            ranked[chunk_id] = ranked.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
            chunk_item[chunk_id] = item_id

    best: dict[uuid.UUID, tuple[float, int]] = {}
    for chunk_id, score in ranked.items():
        item_id = chunk_item[chunk_id]
        if item_id not in best or score > best[item_id][0]:
            best[item_id] = (score, chunk_id)
    top = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)[:limit]
    if not top:
        return []
    rows = await db.execute(
        select(Chunk.id, Chunk.text).where(Chunk.id.in_([c for _, (_, c) in top]))
    )
    texts: dict[int, str] = {cid: txt for cid, txt in rows}
    items = await _summaries(db, [item_id for item_id, _ in top])
    return [
        SearchHit(
            item=items[item_id], snippet=texts[chunk_id][:SNIPPET_CHARS], score=round(score, 5)
        )
        for item_id, (score, chunk_id) in top
    ]


async def events_between(
    db: AsyncSession,
    principal_id: uuid.UUID,
    start: datetime,
    end: datetime,
    *,
    sources: tuple[str, ...] = ("calendar",),
) -> list[SourceItem]:
    rows = await db.scalars(
        select(SourceItem)
        .where(
            SourceItem.principal_id == principal_id,
            SourceItem.source.in_(sources),
            SourceItem.is_deleted.is_(False),
            SourceItem.occurred_at < end,
            func.coalesce(SourceItem.ends_at, SourceItem.occurred_at) > start,
        )
        .order_by(SourceItem.occurred_at)
    )
    return list(rows)


async def recent_mail(
    db: AsyncSession,
    principal_id: uuid.UUID,
    *,
    limit: int = 20,
    folder: str | None = "inbox",
    unread_only: bool = False,
) -> list[SourceItem]:
    stmt = select(SourceItem).where(
        SourceItem.principal_id == principal_id,
        SourceItem.source == "mail",
        SourceItem.is_deleted.is_(False),
    )
    if folder:
        stmt = stmt.where(SourceItem.extra["folder"].astext == folder)
    if unread_only:
        stmt = stmt.where(SourceItem.extra["is_read"].astext == "false")
    return list(await db.scalars(stmt.order_by(SourceItem.occurred_at.desc()).limit(limit)))


async def get_item(
    db: AsyncSession, principal_id: uuid.UUID, item_id: uuid.UUID
) -> SourceItem | None:
    return await db.scalar(
        select(SourceItem).where(SourceItem.id == item_id, SourceItem.principal_id == principal_id)
    )


async def get_thread(
    db: AsyncSession, principal_id: uuid.UUID, thread_id: str, limit: int = 30
) -> list[SourceItem]:
    return list(
        await db.scalars(
            select(SourceItem)
            .where(
                SourceItem.principal_id == principal_id,
                SourceItem.thread_id == thread_id,
                SourceItem.is_deleted.is_(False),
            )
            .order_by(SourceItem.occurred_at)
            .limit(limit)
        )
    )


async def people_by_ids(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, Person]:
    if not ids:
        return {}
    return {p.id: p for p in await db.scalars(select(Person).where(Person.id.in_(ids)))}


async def find_people(
    db: AsyncSession, principal_id: uuid.UUID, query: str, limit: int = 8
) -> list[tuple[Person, Organization | None]]:
    pattern = f"%{query.strip().lower()}%"
    rows = await db.execute(
        select(Person, Organization)
        .outerjoin(Organization, Organization.id == Person.organization_id)
        .where(
            Person.principal_id == principal_id,
            or_(
                func.lower(Person.display_name).like(pattern),
                func.array_to_string(Person.emails, " ").like(pattern),
                and_(Organization.id.is_not(None), func.lower(Organization.name).like(pattern)),
            ),
        )
        .order_by(Person.importance.desc(), Person.last_interaction_at.desc().nulls_last())
        .limit(limit)
    )
    return [(p, o) for p, o in rows]
