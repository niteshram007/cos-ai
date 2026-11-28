"""Typed tool registry. Each tool is a Pydantic input model + async handler + risk metadata the
policy engine reads (Phase 4). Phase 1 tools are read-only."""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.microsoft.graph_client import GraphClient
from app.db.models import Principal
from app.ingestion.embeddings import Embedder

RiskLevel = Literal["read", "draft", "act"]


@dataclass
class ToolContext:
    db: AsyncSession
    principal: Principal
    embedder: Embedder | None
    # item id -> display metadata, for rendering citations in the UI
    citations: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Text the CEO typed in this conversation (trusted source of recipient addresses).
    ceo_texts: list[str] = field(default_factory=list)
    # Delegated Graph client acting as the CEO (actions); None when actions are unavailable.
    graph: GraphClient | None = None
    conversation_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    # Extra events for the UI (e.g. approval cards), drained by the agent loop.
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


Handler = Callable[[ToolContext, Any], Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Handler
    risk_level: RiskLevel = "read"
    reversible: bool = True
    side_effect_scope: Literal["none", "internal", "external"] = "none"

    def api_schema(self) -> dict[str, Any]:
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": schema,
            # Streamed requests: inputs stream as generated; we validate them ourselves below.
            "eager_input_streaming": True,
        }


class ToolInputError(Exception):
    pass


async def run_tool(tool: Tool, ctx: ToolContext, raw_input: Any) -> str:
    """Validate the (untrusted, possibly truncated) input, run the tool, return JSON text."""
    try:
        args = tool.input_model.model_validate(raw_input)
    except ValidationError as exc:
        raise ToolInputError(
            json.dumps(
                {"error": "invalid_input", "details": exc.errors(include_url=False)}, default=str
            )
        ) from exc
    result = await tool.handler(ctx, args)
    return json.dumps(result, default=str, ensure_ascii=False)
