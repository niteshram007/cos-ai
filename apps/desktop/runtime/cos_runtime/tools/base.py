"""Tool definitions shared by every tool family."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from cos_runtime.permissions import PermissionEngine

RiskLevel = Literal["read", "draft", "act"]


class ToolError(Exception):
    """A tool failed or refused; the message is returned to the agent as the error."""


class Refused(ToolError):
    """The local permission engine said no (folders, autonomy, floor, limits)."""


@dataclass
class ToolContext:
    permissions: PermissionEngine
    task_id: str | None = None
    approved: bool = False  # the call carried a valid server-signed `_approval`
    abort: asyncio.Event = field(default_factory=asyncio.Event)
    thumbnail_png: bytes | None = None  # set by screenshot-producing tools for the activity log

    @property
    def workspace(self) -> Path:
        return self.permissions.workspace

    def path(self, raw: str, *, must_exist: bool = False) -> Path:
        return self.permissions.resolve_path(raw, must_exist=must_exist)


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[dict[str, Any]]]
Scope = Callable[[dict[str, Any]], "str | None"]

# Never opened, and never saved by browser_download: they run code when opened.
EXECUTABLE_EXTENSIONS = frozenset(
    (
        ".exe .bat .cmd .com .ps1 .vbs .vbe .js .jse .wsf .wsh .msi .msp .scr .lnk .url .hta "
        ".cpl .jar .sh .app .command .desktop .appimage .pif .reg .scf .inf .run .bin .pkg "
        ".dmg .workflow .terminal .tool .csh .ksh .zsh .bash .py .pyw .pl .rb .applescript "
        ".scpt .deb .rpm"
    ).split()
)


def is_executable_name(name: str) -> bool:
    """True for names whose type runs code when opened (case-insensitive; ignores the trailing
    dots/spaces and NTFS stream suffixes Windows strips)."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1].split(":")[0].rstrip(" .").lower()
    dot = base.rfind(".")
    return dot >= 0 and base[dot:] in EXECUTABLE_EXTENSIONS


def url_origin(url: Any) -> str | None:
    """scheme://host[:port] of an http(s) URL (lowercase, default port dropped), else None."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + (f":{port}" if port and port != default else "")


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    risk_level: RiskLevel
    handler: Handler
    input_schema: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    floor: bool = False
    # ask_once scope for this call (e.g. the web origin): one approval unlocks one scope.
    scope: Scope | None = None
    # Navigation tools: the origin they open becomes usable for the rest of the task.
    navigates: bool = False

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "risk_level": self.risk_level,
            "floor": self.floor,
            "input_schema": self.input_schema,
        }


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


def req_str(data: dict[str, Any], key: str, *, max_len: int = 10_000) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ToolError(f"'{key}' is required")
    if len(value) > max_len:
        raise ToolError(f"'{key}' is too long")
    return value
