"""Private files for the runtime's own data (settings, keys, activity log, thumbnails).

On POSIX, directories are 0700 and files 0600, created with those modes (no window where they
are readable by others). On Windows the per-user profile ACLs already apply; chmod is a no-op.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from pathlib import Path

POSIX = not sys.platform.startswith("win")


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if POSIX:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)
    return path


def chmod_private(path: Path) -> None:
    if POSIX and path.exists():
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)


def write_private(path: Path, data: bytes) -> None:
    """Atomically write `data` to `path` as a 0600 file."""
    # Unique per write: two threads of one process may write the same file at once.
    unique = f"{os.getpid()}.{threading.get_ident()}.{os.urandom(4).hex()}"
    tmp = path.with_name(f".{path.name}.{unique}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if POSIX:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
