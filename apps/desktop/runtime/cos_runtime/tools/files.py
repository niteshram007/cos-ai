"""File tools, confined to granted folders."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from typing import Any

from cos_runtime.tools.base import Refused, Tool, ToolContext, ToolError, obj, req_str

MAX_READ_BYTES = 200_000
MAX_LIST = 500
MAX_SEARCH_RESULTS = 100
MAX_SEARCH_FILE_BYTES = 2_000_000
BULK_DELETE_LIMIT = 20


def _is_git_part(part: str) -> bool:
    # ".git", any case; Windows also accepts ".git." / ".git " / ".git::$INDEX_ALLOCATION" and
    # the 8.3 short name "GIT~1" for the same folder.
    p = part.split(":")[0].rstrip(" .").lower()
    return p == ".git" or p.startswith("git~")


def guard_git(raw: str, resolved: Path) -> None:
    """Refuse changes inside a git folder: a written .git/config (core.fsmonitor, hooks…)
    would run code the next time an allowlisted git command reads the repository."""
    parts = [*Path(raw.replace("\\", "/")).parts, *resolved.parts]
    if any(_is_git_part(part) for part in parts):
        raise Refused("changing anything inside a .git folder is not allowed")


def _mutable(ctx: ToolContext, raw: str, *, must_exist: bool = False) -> Path:
    path = ctx.path(raw, must_exist=must_exist)
    guard_git(raw, path)
    return path


def _is_binary(sample: bytes) -> bool:
    if b"\x00" in sample:
        return True
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


async def fs_list(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    path = ctx.path(a.get("path") or str(ctx.workspace), must_exist=True)
    if not path.is_dir():
        raise ToolError("not a directory")
    entries = []
    for child in sorted(path.iterdir(), key=lambda p: p.name.lower())[:MAX_LIST]:
        try:
            stat = child.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": child.name,
                "type": "dir" if child.is_dir() else "file",
                "size": stat.st_size if child.is_file() else None,
                "modified": stat.st_mtime,
            }
        )
    return {"path": str(path), "entries": entries}


async def fs_read(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    path = ctx.path(req_str(a, "path"), must_exist=True)
    if not path.is_file():
        raise ToolError("not a file")
    with path.open("rb") as fh:
        data = fh.read(MAX_READ_BYTES + 1)
    if _is_binary(data[:8192]):
        raise ToolError("binary file: not readable as text")
    truncated = len(data) > MAX_READ_BYTES
    return {
        "path": str(path),
        "content": data[:MAX_READ_BYTES].decode("utf-8", errors="replace"),
        "truncated": truncated,
    }


async def fs_search(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    query = req_str(a, "query", max_len=200).lower()
    roots = [ctx.path(a["path"], must_exist=True)] if a.get("path") else ctx.permissions.roots()
    in_content = bool(a.get("content", False))

    def walk() -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for name in filenames:
                    full = Path(dirpath) / name
                    hit = query in name.lower()
                    if not hit and in_content:
                        try:
                            if full.stat().st_size <= MAX_SEARCH_FILE_BYTES:
                                blob = full.read_bytes()
                                if not _is_binary(blob[:8192]):
                                    hit = query in blob.decode("utf-8", "ignore").lower()
                        except OSError:
                            continue
                    if hit:
                        results.append({"path": str(full), "name": name})
                        if len(results) >= MAX_SEARCH_RESULTS:
                            return results
        return results

    return {"results": await asyncio.to_thread(walk)}


async def fs_write(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    path = _mutable(ctx, req_str(a, "path"))
    content = a.get("content")
    if not isinstance(content, str):
        raise ToolError("'content' must be text")
    if len(content.encode()) > 5_000_000:
        raise ToolError("content too large")
    if path.exists() and path.is_dir():
        raise ToolError("path is a directory")
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    path.write_text(content, encoding="utf-8")
    return {"path": str(path), "overwritten": existed, "bytes": len(content.encode())}


async def fs_move(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    src = _mutable(ctx, req_str(a, "source"), must_exist=True)
    dst = _mutable(ctx, req_str(a, "destination"))
    if dst.exists() and not dst.is_dir():
        raise ToolError("destination already exists")
    final = Path(shutil.move(str(src), str(dst)))
    return {"from": str(src), "to": str(final)}


def _trash(path: Path) -> str:
    try:
        from send2trash import send2trash

        send2trash(str(path))
        return "trash"
    except Exception as exc:  # no trash available (headless Linux, network drive)
        raise ToolError(f"could not move to trash: {exc}") from exc


async def fs_delete(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    raw = a.get("paths")
    if isinstance(a.get("path"), str):
        raw = [a["path"]]
    if not isinstance(raw, list) or not raw or not all(isinstance(p, str) for p in raw):
        raise ToolError("'paths' must be a non-empty list")
    paths = [_mutable(ctx, p, must_exist=True) for p in raw]
    roots = ctx.permissions.roots()
    if any(p in roots for p in paths):
        raise Refused("refusing to delete a granted folder itself")
    count = 0
    for p in paths:
        count += sum(len(files) for _, _, files in os.walk(p)) if p.is_dir() else 1
    if count > BULK_DELETE_LIMIT:
        raise Refused(f"refusing to delete {count} files at once (limit {BULK_DELETE_LIMIT})")
    results = [{"path": str(p), "method": _trash(p)} for p in paths]
    return {"deleted": results}


PATH = {"type": "string", "description": "Absolute path, or relative to the workspace folder."}

FILE_TOOLS = [
    Tool(
        "fs_list",
        "List a folder (inside folders the CEO granted).",
        "read",
        fs_list,
        obj({"path": PATH}),
    ),
    Tool(
        "fs_read",
        "Read a text file (up to 200 KB).",
        "read",
        fs_read,
        obj({"path": PATH}, ["path"]),
    ),
    Tool(
        "fs_search",
        "Find files by name (or content with content=true) in granted folders.",
        "read",
        fs_search,
        obj({"query": {"type": "string"}, "path": PATH, "content": {"type": "boolean"}}, ["query"]),
    ),
    Tool(
        "fs_write",
        "Create or overwrite a text file in a granted folder.",
        "draft",
        fs_write,
        obj({"path": PATH, "content": {"type": "string"}}, ["path", "content"]),
    ),
    Tool(
        "fs_move",
        "Move or rename a file within granted folders.",
        "act",
        fs_move,
        obj({"source": PATH, "destination": PATH}, ["source", "destination"]),
    ),
    Tool(
        "fs_delete",
        "Move files to the trash (max 20 files, granted folders only).",
        "act",
        fs_delete,
        obj({"paths": {"type": "array", "items": PATH}}, ["paths"]),
        floor=True,
    ),
]
