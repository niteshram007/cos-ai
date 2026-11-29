"""Local activity log (SQLite) with screenshot thumbnails and 7-day retention."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

RETENTION_SECONDS = 7 * 24 * 3600
_SECRETISH = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|otp|code)\s*[:=]\s*\S+"
    r"|\b\d{13,19}\b"  # card-like numbers
    r"|sk-[A-Za-z0-9_-]{16,}"
)


def redact(text: str) -> str:
    return _SECRETISH.sub("[REDACTED]", text)


def summarize_input(tool: str, data: dict[str, Any], limit: int = 300) -> str:
    parts = []
    for key, value in data.items():
        if key.startswith("_"):
            continue
        if key in ("content", "value", "text") and isinstance(value, str) and len(value) > 80:
            value = value[:80] + "…"
        parts.append(f"{key}={value!r}")
    return redact(f"{tool}({', '.join(parts)})")[:limit]


class ActivityLog:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.thumbs = directory / "thumbnails"
        self.thumbs.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(directory / "activity.sqlite3", check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS activity ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, task_id TEXT,"
            " tool TEXT NOT NULL, summary TEXT NOT NULL, ok INTEGER NOT NULL,"
            " error TEXT, thumbnail TEXT)"
        )
        self._db.commit()

    def record(
        self,
        *,
        tool: str,
        summary: str,
        ok: bool,
        task_id: str | None = None,
        error: str | None = None,
        thumbnail_png: bytes | None = None,
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO activity (ts, task_id, tool, summary, ok, error) VALUES (?,?,?,?,?,?)",
                (time.time(), task_id, tool, summary, int(ok), redact(error) if error else None),
            )
            row_id = int(cur.lastrowid or 0)
            if thumbnail_png:
                path = self.thumbs / f"{row_id}.png"
                path.write_bytes(thumbnail_png)
                self._db.execute("UPDATE activity SET thumbnail=? WHERE id=?", (path.name, row_id))
            self._db.commit()
            return row_id

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, task_id, tool, summary, ok, error, thumbnail FROM activity"
                " ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [
            {
                "id": r[0],
                "ts": r[1],
                "task_id": r[2],
                "tool": r[3],
                "summary": r[4],
                "ok": bool(r[5]),
                "error": r[6],
                "thumbnail": f"/activity/thumbnail/{r[0]}" if r[7] else None,
            }
            for r in rows
        ]

    def thumbnail_path(self, row_id: int) -> Path | None:
        with self._lock:
            row = self._db.execute(
                "SELECT thumbnail FROM activity WHERE id=?", (row_id,)
            ).fetchone()
        if not row or not row[0]:
            return None
        path = self.thumbs / row[0]
        return path if path.exists() else None

    def purge(self, now: float | None = None) -> int:
        cutoff = (now or time.time()) - RETENTION_SECONDS
        with self._lock:
            rows = self._db.execute(
                "SELECT thumbnail FROM activity WHERE ts < ? AND thumbnail IS NOT NULL", (cutoff,)
            ).fetchall()
            for (name,) in rows:
                (self.thumbs / name).unlink(missing_ok=True)
            cur = self._db.execute("DELETE FROM activity WHERE ts < ?", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def close(self) -> None:
        self._db.close()
