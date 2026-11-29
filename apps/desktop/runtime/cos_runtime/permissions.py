"""Local permission engine — the device-side gate (defense in depth: the cloud also gates).

- Folder sandbox: every path is resolved with realpath (so symlinks are followed) and must land
  inside a granted folder.
- Autonomy per tool: off | ask | ask_once | auto. `unhinged` turns every non-floor tool into
  auto. Floor tools always need an approval from the CEO (`_approval_id`) and can't be set
  below "ask".
"""

from __future__ import annotations

import os
from collections import OrderedDict
from pathlib import Path

from cos_runtime.config import AUTONOMY_LEVELS, SettingsStore
from cos_runtime.tools.base import Refused, Tool, ToolError

__all__ = ["PermissionEngine", "Refused", "default_level"]


def default_level(tool: Tool) -> str:
    if tool.floor:
        return "ask"
    return {"read": "auto", "draft": "auto", "act": "ask_once"}[tool.risk_level]


class PermissionEngine:
    MAX_REMEMBERED = 500

    def __init__(self, store: SettingsStore, tools: dict[str, Tool]) -> None:
        self.store = store
        self.tools = tools
        self._approved: OrderedDict[tuple[str, str], None] = OrderedDict()

    # --- folders -------------------------------------------------------------------
    @property
    def workspace(self) -> Path:
        return Path(self.store.settings.workspace)

    def roots(self) -> list[Path]:
        roots = []
        for folder in self.store.settings.granted_folders:
            try:
                roots.append(Path(os.path.realpath(Path(folder).expanduser())))
            except OSError:
                continue
        return roots

    def resolve_path(self, raw: str, *, must_exist: bool = False) -> Path:
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            raise Refused("a path is required")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = self.workspace / candidate
        real = Path(os.path.realpath(candidate))
        if not any(real == root or real.is_relative_to(root) for root in self.roots()):
            raise Refused(f"'{raw}' is outside the folders you granted to the Chief of Staff")
        if must_exist and not real.exists():
            raise ToolError(f"'{raw}' does not exist")
        return real

    # --- autonomy ------------------------------------------------------------------
    def level(self, name: str) -> str:
        tool = self.tools[name]
        override = self.store.settings.autonomy.get(name)
        level = override if override in AUTONOMY_LEVELS else default_level(tool)
        if tool.floor and level in ("ask_once", "auto"):
            level = "ask"  # floor tools can't be lowered below "ask"
        return level

    def effective(self, name: str) -> str:
        level = self.level(name)
        if self.store.settings.unhinged and level != "off" and not self.tools[name].floor:
            return "auto"
        return level

    def autonomy_map(self) -> dict[str, str]:
        return {name: self.level(name) for name in self.tools}

    def check(self, name: str, task_id: str | None, approved: bool) -> None:
        if name not in self.tools:
            raise Refused(f"unknown tool '{name}'")
        level = self.effective(name)
        if level == "off":
            raise Refused(f"'{name}' is turned off on this device")
        if self.tools[name].floor or level == "ask":
            if not approved:
                raise Refused(f"'{name}' needs the CEO's approval for every use")
            return
        if level == "auto":
            return
        # ask_once: one approval per task unlocks the tool for the rest of that task.
        key = (task_id or "-", name)
        if approved:
            self._approved[key] = None
            self._approved.move_to_end(key)
            while len(self._approved) > self.MAX_REMEMBERED:
                self._approved.popitem(last=False)
            return
        if key not in self._approved or task_id is None:
            raise Refused(f"'{name}' needs the CEO's approval once for this task")

    def validate_settings(self, autonomy: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for name, level in autonomy.items():
            if name not in self.tools:
                continue
            if level not in AUTONOMY_LEVELS:
                raise ToolError(f"invalid autonomy level '{level}' for {name}")
            if self.tools[name].floor and level in ("ask_once", "auto"):
                level = "ask"
            cleaned[name] = level
        return cleaned
