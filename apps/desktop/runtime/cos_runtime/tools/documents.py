"""Documents: generation into the workspace folder (DOCX, XLSX, PDF, Markdown) and fetching the
CEO's documents from the server's document library."""

from __future__ import annotations

import mimetypes
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from cos_runtime.tools.base import Tool, ToolContext, ToolError, obj, req_str
from cos_runtime.tools.files import guard_git

FORMATS = ("docx", "xlsx", "pdf", "md")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9 ._()-]")


def _target(ctx: ToolContext, filename: str, fmt: str) -> Path:
    name = _SAFE_NAME.sub("_", Path(filename).name).strip(" .") or "document"
    if not name.lower().endswith(f".{fmt}"):
        name = f"{name}.{fmt}"
    path = ctx.path(str(ctx.workspace / name))
    guard_git(name, path)
    return path


# Spreadsheet apps evaluate cells starting with these as formulas (also after CSV export).
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _blocks(markdown: str) -> list[tuple[str, str]]:
    """Tiny Markdown reader: headings (#..###), bullets, paragraphs."""
    out: list[tuple[str, str]] = []
    for line in markdown.splitlines():
        s = line.rstrip()
        if not s.strip():
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", s)
        if m:
            out.append((f"h{len(m.group(1))}", m.group(2)))
        elif re.match(r"^\s*[-*•]\s+", s):
            out.append(("bullet", re.sub(r"^\s*[-*•]\s+", "", s)))
        else:
            out.append(("p", s.strip()))
    return out


def _plain(text: str) -> str:
    return text.replace("**", "").replace("__", "")


def _docx(path: Path, title: str, content: str) -> None:
    from docx import Document

    doc = Document()
    if title:
        doc.add_heading(title, level=0)
    for kind, text in _blocks(content):
        if kind.startswith("h"):
            doc.add_heading(_plain(text), level=int(kind[1]))
        elif kind == "bullet":
            doc.add_paragraph(_plain(text), style="List Bullet")
        else:
            doc.add_paragraph(_plain(text))
    doc.save(str(path))


def _xlsx(path: Path, title: str, rows: list[list[Any]]) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = (title or "Sheet1")[:31]
    for row in rows:
        ws.append([c if isinstance(c, (int, float)) or c is None else str(c) for c in row])
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str) and cell.value.startswith(_FORMULA_START):
                # Text, never a formula: written as a string cell and shown with a quote prefix.
                cell.data_type = "s"
                cell.quotePrefix = True
    wb.save(str(path))


def _pdf(path: Path, title: str, content: str) -> None:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    def safe(text: str) -> str:  # core fonts are Latin-1
        return _plain(text).encode("latin-1", "replace").decode("latin-1")

    if title:
        pdf.set_font("Helvetica", "B", 18)
        pdf.multi_cell(0, 10, safe(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)
    for kind, text in _blocks(content):
        if kind.startswith("h"):
            pdf.set_font("Helvetica", "B", {"h1": 15, "h2": 13, "h3": 12}[kind])
            pdf.multi_cell(0, 8, safe(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        elif kind == "bullet":
            pdf.set_font("Helvetica", "", 11)
            pdf.multi_cell(0, 6, safe(f"- {text}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        else:
            pdf.set_font("Helvetica", "", 11)
            pdf.multi_cell(0, 6, safe(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(1)
    pdf.output(str(path))


async def doc_create(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    fmt = a.get("format")
    if fmt not in FORMATS:
        raise ToolError(f"format must be one of {', '.join(FORMATS)}")
    path = _target(ctx, req_str(a, "filename", max_len=200), fmt)
    title = str(a.get("title") or "")[:200]
    if fmt == "xlsx":
        rows = a.get("rows")
        if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            raise ToolError("'rows' must be a list of rows (lists)")
        if len(rows) > 50_000:
            raise ToolError("too many rows")
        _xlsx(path, title, rows)
    else:
        content = a.get("content")
        if not isinstance(content, str):
            raise ToolError("'content' (Markdown) is required")
        if fmt == "md":
            path.write_text((f"# {title}\n\n" if title else "") + content, encoding="utf-8")
        elif fmt == "docx":
            _docx(path, title, content)
        else:
            _pdf(path, title, content)
    return {"path": str(path), "format": fmt, "bytes": path.stat().st_size}


# Set by the runtime: downloads a document with the device token → (filename, content type, bytes).
Fetcher = Callable[[str], Awaitable[tuple[str, str, bytes]]]
_fetcher: Fetcher | None = None


def configure(fetcher: Fetcher | None) -> None:
    global _fetcher
    _fetcher = fetcher


def _safe_filename(name: str, document_id: str, content_type: str) -> str:
    # Path(...).name drops any directory part (also Windows-style) the server might send.
    clean = _SAFE_NAME.sub("_", Path(name.replace("\\", "/")).name).strip(" .")
    if not clean:
        ext = mimetypes.guess_extension(content_type or "") or ""
        clean = f"document-{document_id[:8]}{ext}"
    return clean[:180]


def _write_new(folder: Path, name: str, data: bytes) -> Path:
    """Write `data` under `folder`, never overwriting: "name.pdf", "name (1).pdf", ..."""
    stem, dot, ext = name.rpartition(".")
    if not stem:
        stem, dot, ext = name, "", ""
    for i in range(1000):
        candidate = folder / (name if i == 0 else f"{stem} ({i}){dot}{ext}")
        try:
            # O_EXCL also refuses an existing symlink, so nothing outside the folder is written.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            fd = os.open(candidate, flags)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return candidate
    raise ToolError("too many files with that name in the folder")


async def document_fetch(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    document_id = req_str(a, "document_id", max_len=128)
    folder_raw = a.get("folder")
    if folder_raw is not None and not isinstance(folder_raw, str):
        raise ToolError("'folder' must be a path or null")
    folder = ctx.path(folder_raw or str(ctx.workspace))
    guard_git(folder_raw or "", folder)
    if folder.exists() and not folder.is_dir():
        raise ToolError("'folder' is not a folder")
    if _fetcher is None:
        raise ToolError("document downloads are not available")
    name, content_type, data = await _fetcher(document_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = _write_new(folder, _safe_filename(name, document_id, content_type), data)
    return {"path": str(target), "bytes": len(data)}


DOCUMENT_TOOLS = [
    Tool(
        "doc_create",
        "Create a document in the workspace folder: docx/pdf/md from Markdown content, or xlsx "
        "from rows.",
        "draft",
        doc_create,
        obj(
            {
                "format": {"type": "string", "enum": list(FORMATS)},
                "filename": {"type": "string"},
                "title": {"type": "string"},
                "content": {"type": "string", "description": "Markdown (docx, pdf, md)"},
                "rows": {"type": "array", "items": {"type": "array"}, "description": "xlsx rows"},
            },
            ["format", "filename"],
        ),
    ),
    Tool(
        "document_fetch",
        "Download one of the CEO's documents from the Chief of Staff document library into the "
        "workspace folder (or another granted folder). Never overwrites: adds a number to the "
        "name if the file exists.",
        "draft",
        document_fetch,
        obj(
            {
                "document_id": {"type": "string", "description": "Document id from the library"},
                "folder": {
                    "type": ["string", "null"],
                    "description": "Granted folder to save into (default: the workspace folder)",
                },
            },
            ["document_id"],
        ),
    ),
]
