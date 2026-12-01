"""Local activity log (SQLite) with screenshot thumbnails and 7-day retention.

At rest, the summary/error text and the thumbnails are encrypted with AES-256-GCM under a key
kept in the OS keyring (see credentials.data_key). The database and thumbnail files are 0600 in
0700 folders on POSIX. Rows and thumbnails older than 7 days are deleted.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cos_runtime.securefs import chmod_private, private_dir, write_private

log = logging.getLogger(__name__)
RETENTION_SECONDS = 7 * 24 * 3600
_PREFIX = "enc1:"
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


class _Cipher:
    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(key)

    def seal(self, data: bytes, aad: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, data, aad)

    def open(self, blob: bytes, aad: bytes) -> bytes:
        return self._aead.decrypt(blob[:12], blob[12:], aad)

    def seal_text(self, text: str | None, aad: bytes) -> str | None:
        if text is None:
            return None
        return _PREFIX + base64.b64encode(self.seal(text.encode("utf-8"), aad)).decode()

    def open_text(self, value: str | None, aad: bytes) -> str | None:
        if value is None or not value.startswith(_PREFIX):
            return value  # legacy plaintext row (encrypted on startup)
        try:
            return self.open(base64.b64decode(value[len(_PREFIX) :]), aad).decode("utf-8")
        except (InvalidTag, ValueError):
            return "[unreadable]"


class ActivityLog:
    def __init__(self, directory: Path, *, key: bytes | None = None) -> None:
        self.directory = private_dir(directory)
        self.thumbs = private_dir(directory / "thumbnails")
        self._cipher = _Cipher(key or AESGCM.generate_key(bit_length=256))
        self._lock = threading.Lock()
        db_path = directory / "activity.sqlite3"
        if not db_path.exists():
            write_private(db_path, b"")
        chmod_private(db_path)
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute("PRAGMA secure_delete=ON")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS activity ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, task_id TEXT,"
            " tool TEXT NOT NULL, summary TEXT NOT NULL, ok INTEGER NOT NULL,"
            " error TEXT, thumbnail TEXT)"
        )
        self._db.commit()
        self._encrypt_legacy()
        self.purge()

    @staticmethod
    def _aad(row_id: int, field: str) -> bytes:
        return f"cos-activity:{row_id}:{field}".encode()

    def _encrypt_legacy(self) -> None:
        """Encrypt rows and thumbnails written by older versions in plaintext."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, summary, error, thumbnail FROM activity"
                " WHERE summary NOT LIKE 'enc1:%' OR thumbnail LIKE '%.png'"
            ).fetchall()
            if not rows:
                return
            for row_id, summary, error, thumb in rows:
                if not str(summary).startswith(_PREFIX):
                    summary = self._cipher.seal_text(summary, self._aad(row_id, "summary"))
                    error = self._cipher.seal_text(error, self._aad(row_id, "error"))
                if thumb and thumb.endswith(".png"):
                    old = self.thumbs / thumb
                    thumb = None
                    if old.exists():
                        thumb = self._write_thumb(row_id, old.read_bytes())
                        old.unlink(missing_ok=True)
                self._db.execute(
                    "UPDATE activity SET summary=?, error=?, thumbnail=? WHERE id=?",
                    (summary, error, thumb, row_id),
                )
            self._db.commit()
            with contextlib.suppress(sqlite3.Error):
                self._db.execute("VACUUM")  # drop the plaintext pages

    def _write_thumb(self, row_id: int, png: bytes) -> str:
        name = f"{row_id}.bin"
        write_private(self.thumbs / name, self._cipher.seal(png, self._aad(row_id, "thumbnail")))
        return name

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
                "INSERT INTO activity (ts, task_id, tool, summary, ok) VALUES (?,?,?,?,?)",
                (time.time(), task_id, tool, "", int(ok)),
            )
            row_id = int(cur.lastrowid or 0)
            thumb = self._write_thumb(row_id, thumbnail_png) if thumbnail_png else None
            self._db.execute(
                "UPDATE activity SET summary=?, error=?, thumbnail=? WHERE id=?",
                (
                    self._cipher.seal_text(summary, self._aad(row_id, "summary")),
                    self._cipher.seal_text(
                        redact(error) if error else None, self._aad(row_id, "error")
                    ),
                    thumb,
                    row_id,
                ),
            )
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
                "summary": self._cipher.open_text(r[4], self._aad(r[0], "summary")),
                "ok": bool(r[5]),
                "error": self._cipher.open_text(r[6], self._aad(r[0], "error")),
                "thumbnail": f"/activity/thumbnail/{r[0]}" if r[7] else None,
            }
            for r in rows
        ]

    def thumbnail(self, row_id: int) -> bytes | None:
        """The decrypted PNG thumbnail of an activity row, if any."""
        with self._lock:
            row = self._db.execute(
                "SELECT thumbnail FROM activity WHERE id=?", (row_id,)
            ).fetchone()
        if not row or not row[0]:
            return None
        path = self.thumbs / row[0]
        if not path.exists():
            return None
        try:
            return self._cipher.open(path.read_bytes(), self._aad(row_id, "thumbnail"))
        except (InvalidTag, ValueError):
            log.warning("thumbnail %s could not be decrypted", row_id)
            return None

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
            # Thumbnails whose row is gone (crash between writes, older layouts).
            known = {
                r[0]
                for r in self._db.execute(
                    "SELECT thumbnail FROM activity WHERE thumbnail IS NOT NULL"
                ).fetchall()
            }
            for path in self.thumbs.iterdir():
                if path.name not in known and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            return cur.rowcount

    def close(self) -> None:
        self._db.close()
