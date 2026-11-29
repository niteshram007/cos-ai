# ruff: noqa: E501
"""Document library API: upload, list/search, download and delete the user's files."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import or_, select

from app.api.deps import CurrentSession, DbDep, SettingsDep
from app.audit.writer import write_audit
from app.db.models import Conversation, Document
from app.documents.service import DocumentError, delete_file, doc_view, file_path, save_upload

router = APIRouter(prefix="/documents", tags=["documents"])


async def _owned(db: DbDep, session: CurrentSession, document_id: uuid.UUID) -> Document:
    doc = await db.get(Document, document_id)
    if doc is None or doc.principal_id != session.principal_uuid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return doc


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload(
    session: CurrentSession,
    db: DbDep,
    settings: SettingsDep,
    file: UploadFile = File(...),
    conversation_id: uuid.UUID | None = Form(default=None),
) -> dict[str, Any]:
    limit = settings.document_max_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if conversation_id is not None:
        conv = await db.get(Conversation, conversation_id)
        if conv is None or conv.principal_id != session.principal_uuid:
            conversation_id = None
    try:
        doc = await save_upload(
            db, session.principal_uuid, file.filename or "document", data, conversation_id
        )
    except DocumentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await write_audit(
        db,
        action="document.uploaded",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=str(doc.id),
        details={"kind": doc.kind, "bytes": doc.size_bytes},
    )
    await db.commit()
    await db.refresh(doc)
    return doc_view(doc)


@router.get("")
async def list_documents(
    session: CurrentSession,
    db: DbDep,
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    stmt = select(Document).where(Document.principal_id == session.principal_uuid)
    if q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(Document.filename.ilike(pattern), Document.text.ilike(pattern)))
    rows = await db.scalars(stmt.order_by(Document.created_at.desc()).limit(limit))
    return {"documents": [doc_view(d) for d in rows]}


@router.get("/{document_id}")
async def get_document(
    document_id: uuid.UUID, session: CurrentSession, db: DbDep, full: bool = False
) -> dict[str, Any]:
    """Metadata and a preview; `full=true` adds the text (up to 60k characters) for in-chat
    previews of documents and decks."""
    doc = await _owned(db, session, document_id)
    view = {**doc_view(doc), "preview": (doc.text or "")[:4000]}
    if full:
        view["text"] = (doc.text or "")[:60_000]
    return view


@router.get("/{document_id}/file")
async def download(document_id: uuid.UUID, session: CurrentSession, db: DbDep) -> FileResponse:
    doc = await _owned(db, session, document_id)
    return FileResponse(file_path(doc), media_type=doc.media_type, filename=doc.filename)


@router.delete("/{document_id}")
async def delete_document(
    document_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, str]:
    doc = await _owned(db, session, document_id)
    await delete_file(doc)
    await db.delete(doc)
    await write_audit(
        db,
        action="document.deleted",
        actor_type="user",
        actor_id=str(session.principal_uuid),
        principal_id=session.principal_uuid,
        target=str(document_id),
    )
    await db.commit()
    return {"status": "deleted"}
