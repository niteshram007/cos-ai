# ruff: noqa: E501
"""Document library: validate and store uploads, extract text, and turn documents into the
content blocks Claude reads (native PDF, extracted text for Office files, images as images).

Files are stored under DOCUMENTS_DIR/<principal id>/<document id> (never the user's filename,
so no path tricks). Conversations store only a small reference block (`cos_document`), which
is expanded back into the real content when history is replayed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import uuid
from pathlib import Path
from typing import Any

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import Document

MAX_TEXT_CHARS = 400_000  # stored for search/reading
PROMPT_TEXT_CHARS = 150_000  # sent inline when attached to a conversation
PDF_NATIVE_MAX_BYTES = 20 * 1024 * 1024
PDF_NATIVE_MAX_PAGES = 100

# extension -> (kind, media type)
TYPES: dict[str, tuple[str, str]] = {
    ".pdf": ("pdf", "application/pdf"),
    ".docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ".pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".txt": ("text", "text/plain"),
    ".md": ("text", "text/markdown"),
    ".csv": ("text", "text/csv"),
    ".json": ("text", "application/json"),
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".gif": ("image", "image/gif"),
}
_MAGIC = {
    "pdf": (b"%PDF",),
    "docx": (b"PK\x03\x04",),
    "xlsx": (b"PK\x03\x04",),
    "pptx": (b"PK\x03\x04",),
    "image/png": (b"\x89PNG",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}
_SAFE = re.compile(r"[^\w.\- ()]+")


class DocumentError(ValueError):
    pass


def safe_name(name: str) -> str:
    base = Path(name.replace("\\", "/")).name.strip() or "document"
    return _SAFE.sub("_", base)[:200]


def classify(filename: str, data: bytes) -> tuple[str, str]:
    ext = Path(filename).suffix.lower()
    if ext not in TYPES:
        raise DocumentError(
            "unsupported file type; use PDF, Word (.docx), Excel (.xlsx), text, CSV, "
            "Markdown, JSON or an image"
        )
    kind, media_type = TYPES[ext]
    expected = _MAGIC.get(kind) or _MAGIC.get(media_type)
    if expected and not data.startswith(expected):
        raise DocumentError("the file's contents don't match its extension")
    if kind == "text":
        try:
            data[:200_000].decode("utf-8")
        except UnicodeDecodeError:
            try:
                data[:200_000].decode("utf-16")
            except UnicodeDecodeError as exc:
                raise DocumentError("text files must be UTF-8") from exc
    return kind, media_type


def extract_text(kind: str, data: bytes) -> tuple[str | None, int | None]:
    """(text, pages). Best effort: a file that can't be parsed is still stored."""
    try:
        if kind == "pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            parts = []
            for i, page in enumerate(reader.pages):
                parts.append(f"[Page {i + 1}]\n{page.extract_text() or ''}")
                if sum(len(p) for p in parts) > MAX_TEXT_CHARS:
                    break
            return "\n\n".join(parts)[:MAX_TEXT_CHARS], len(reader.pages)
        if kind == "docx":
            import docx

            d = docx.Document(io.BytesIO(data))
            lines = [p.text for p in d.paragraphs if p.text.strip()]
            for table in d.tables:
                for row in table.rows:
                    lines.append(" | ".join(c.text.strip() for c in row.cells))
            return "\n".join(lines)[:MAX_TEXT_CHARS], None
        if kind == "xlsx":
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            out: list[str] = []
            for ws in wb.worksheets:
                out.append(f"[Sheet: {ws.title}]")
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None for v in row):
                        out.append("\t".join("" if v is None else str(v) for v in row))
                    if sum(len(x) for x in out) > MAX_TEXT_CHARS:
                        break
            return "\n".join(out)[:MAX_TEXT_CHARS], len(wb.worksheets)
        if kind == "pptx":
            from pptx import Presentation

            prs = Presentation(io.BytesIO(data))
            out = []
            for i, slide in enumerate(prs.slides, 1):
                out.append(f"[Slide {i}]")
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        out.extend(p.text for p in shape.text_frame.paragraphs if p.text.strip())
            return "\n".join(out)[:MAX_TEXT_CHARS], len(prs.slides)
        if kind == "text":
            try:
                return data.decode("utf-8")[:MAX_TEXT_CHARS], None
            except UnicodeDecodeError:
                return data.decode("utf-16", errors="replace")[:MAX_TEXT_CHARS], None
    except Exception:  # noqa: BLE001 - parsing untrusted files; keep the upload, skip text
        return None, None
    return None, None


def storage_root() -> Path:
    return Path(get_settings().documents_dir)


def file_path(doc: Document) -> Path:
    path = (storage_root() / doc.storage_key).resolve()
    if storage_root().resolve() not in path.parents:
        raise DocumentError("invalid storage key")
    return path


async def save_upload(
    db: AsyncSession,
    principal_id: uuid.UUID,
    filename: str,
    data: bytes,
    conversation_id: uuid.UUID | None = None,
) -> Document:
    limit = get_settings().document_max_mb * 1024 * 1024
    if not data:
        raise DocumentError("the file is empty")
    if len(data) > limit:
        raise DocumentError(f"the file is larger than {get_settings().document_max_mb} MB")
    name = safe_name(filename)
    kind, media_type = classify(name, data)
    text, pages = await anyio.to_thread.run_sync(extract_text, kind, data)
    doc_id = uuid.uuid4()
    key = f"{principal_id}/{doc_id}"
    path = storage_root() / key
    await anyio.to_thread.run_sync(lambda: path.parent.mkdir(parents=True, exist_ok=True))
    await anyio.Path(path).write_bytes(data)
    doc = Document(
        id=doc_id,
        principal_id=principal_id,
        filename=name,
        media_type=media_type,
        kind=kind,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        storage_key=key,
        text=text,
        text_chars=len(text or ""),
        pages=pages,
        conversation_id=conversation_id,
    )
    db.add(doc)
    await db.flush()
    return doc


async def delete_file(doc: Document) -> None:
    try:
        await anyio.Path(file_path(doc)).unlink(missing_ok=True)
    except (OSError, DocumentError):
        pass


def doc_view(d: Document) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "filename": d.filename,
        "media_type": d.media_type,
        "kind": d.kind,
        "size_bytes": d.size_bytes,
        "pages": d.pages,
        "text_chars": d.text_chars,
        "readable": bool(d.text) or d.kind in ("pdf", "image"),
        "conversation_id": str(d.conversation_id) if d.conversation_id else None,
        "created_at": d.created_at.isoformat() if d.created_at else None,
    }


# --- content blocks for Claude ------------------------------------------------------------
def reference_block(doc: Document) -> dict[str, Any]:
    """What a conversation stores in place of the document's content."""
    return {"type": "cos_document", "document_id": str(doc.id), "filename": doc.filename}


async def api_block(doc: Document) -> dict[str, Any]:
    """The block Claude reads for an attached document."""
    if doc.kind == "image":
        data = await anyio.Path(file_path(doc)).read_bytes()
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": doc.media_type,
                "data": base64.b64encode(data).decode(),
            },
        }
    if (
        doc.kind == "pdf"
        and doc.size_bytes <= PDF_NATIVE_MAX_BYTES
        and (doc.pages or 0) <= PDF_NATIVE_MAX_PAGES
    ):
        data = await anyio.Path(file_path(doc)).read_bytes()
        return {
            "type": "document",
            "title": doc.filename,
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": base64.b64encode(data).decode(),
            },
        }
    text = (doc.text or "")[
        :PROMPT_TEXT_CHARS
    ] or "(No readable text could be extracted from this file.)"
    if doc.text and len(doc.text) > PROMPT_TEXT_CHARS:
        text += f"\n\n[Truncated: {doc.text_chars} characters in total; use read_document for the rest.]"
    return {
        "type": "document",
        "title": doc.filename,
        "source": {"type": "text", "media_type": "text/plain", "data": text},
    }


def attachment_note(docs: list[Document]) -> str:
    names = ", ".join(f"{d.filename} (id {d.id})" for d in docs)
    return f"[Attached: {names}]"


async def save_generated(
    db: AsyncSession,
    principal_id: uuid.UUID,
    filename: str,
    kind: str,
    media_type: str,
    data: bytes,
    text: str,
    conversation_id: uuid.UUID | None = None,
) -> Document:
    """Store a document the agent produced (already rendered, so no type sniffing)."""
    doc_id = uuid.uuid4()
    key = f"{principal_id}/{doc_id}"
    path = storage_root() / key
    await anyio.to_thread.run_sync(lambda: path.parent.mkdir(parents=True, exist_ok=True))
    await anyio.Path(path).write_bytes(data)
    doc = Document(
        id=doc_id,
        principal_id=principal_id,
        filename=safe_name(filename),
        media_type=media_type,
        kind=kind,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        storage_key=key,
        text=text[:MAX_TEXT_CHARS],
        text_chars=min(len(text), MAX_TEXT_CHARS),
        pages=None,
        conversation_id=conversation_id,
    )
    db.add(doc)
    await db.flush()
    return doc
