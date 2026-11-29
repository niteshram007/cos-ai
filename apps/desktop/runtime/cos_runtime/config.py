"""Runtime paths and persisted settings (granted folders, autonomy levels, pairing info)."""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

APP_NAME = "ChiefOfStaff"
AUTONOMY_LEVELS = ("off", "ask", "ask_once", "auto")


def data_dir() -> Path:
    path = Path(os.environ.get("COS_DATA_DIR") or user_data_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_workspace() -> Path:
    return Path(os.environ.get("COS_WORKSPACE") or (Path.home() / APP_NAME))


def platform_name() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


@dataclass
class Settings:
    workspace: str = ""
    granted_folders: list[str] = field(default_factory=list)
    # Explicit per-tool overrides; tools not listed use their default level.
    autonomy: dict[str, str] = field(default_factory=dict)
    unhinged: bool = False
    server_url: str = ""
    device_id: str = ""
    device_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SettingsStore:
    """JSON file in the data dir. Thread-safe; writes are atomic (temp file + replace)."""

    def __init__(self, directory: Path) -> None:
        self._path = directory / "settings.json"
        self._lock = threading.Lock()
        self.settings = self._load()

    def _load(self) -> Settings:
        settings = Settings()
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text())
                for key, value in raw.items():
                    if hasattr(settings, key):
                        setattr(settings, key, value)
            except (ValueError, OSError):
                pass
        if not settings.workspace:
            settings.workspace = str(default_workspace())
        workspace = Path(settings.workspace).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        settings.workspace = str(workspace.resolve())
        if settings.workspace not in settings.granted_folders:
            settings.granted_folders.insert(0, settings.workspace)
        return settings

    def save(self) -> None:
        with self._lock:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.settings.to_dict(), indent=2))
            os.replace(tmp, self._path)
