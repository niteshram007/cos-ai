"""Tool definitions shared by every tool family."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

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
    approved: bool = False  # the call carried an `_approval_id`
    abort: asyncio.Event = field(default_factory=asyncio.Event)
    thumbnail_png: bytes | None = None  # set by screenshot-producing tools for the activity log

    @property
    def workspace(self) -> Path:
        return self.permissions.workspace

    def path(self, raw: str, *, must_exist: bool = False) -> Path:
        return self.permissions.resolve_path(raw, must_exist=must_exist)


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[dict[str, Any]]]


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
