"""Single-call Claude helpers for the intelligence pipeline (workflow tier, not the agent loop).

Structured calls use `output_config.format` (JSON schema) and are validated with Pydantic.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol, TypeVar

import anthropic
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.metrics import record_llm

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    pass


class LLMRefusal(LLMError):
    pass


class LLMClient(Protocol):
    @property
    def beta(self) -> Any: ...


@asynccontextmanager
async def worker_llm() -> AsyncIterator[anthropic.AsyncAnthropic]:
    """A client per task run: Celery tasks each run their own event loop."""
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise LLMError("ANTHROPIC_API_KEY is not configured")
    client = anthropic.AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        max_retries=3,
        default_headers=settings.anthropic_headers,
    )
    try:
        yield client
    finally:
        await client.close()


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema → a self-contained strict schema: $defs inlined, every property
    required (optional values are expressed as nullable), no additional properties."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            node = {
                # Field names under "properties" are kept as they are: a field may itself be
                # called "title" (only the schema's own title/default/format keywords go).
                k: ({pk: walk(pv) for pk, pv in v.items()} if k == "properties" else walk(v))
                for k, v in node.items()
                if k not in ("title", "default", "format")
            }
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            return node
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(raw)


def _final_text(blocks: list[Any]) -> str:
    last_fallback = max(
        (i for i, b in enumerate(blocks) if getattr(b, "type", None) == "fallback"), default=-1
    )
    texts = [
        getattr(b, "text", "")
        for i, b in enumerate(blocks)
        if i > last_fallback and getattr(b, "type", None) == "text"
    ]
    return "".join(texts)


async def structured_call(
    client: LLMClient,
    *,
    system: str,
    user: str,
    output: type[T],
    effort: str,
    max_tokens: int = 16_000,
    route: str = "structured",
    usage_out: dict[str, Any] | None = None,
) -> T:
    """`usage_out`, when given, receives {"model", "usage"} for cost accounting."""
    settings = get_settings()
    message = await client.beta.messages.create(
        model=settings.anthropic_model,
        max_tokens=max_tokens,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user}],
        output_config={
            "effort": effort,
            "format": {"type": "json_schema", "schema": strict_schema(output)},
        },
    )
    record_llm(route, message.stop_reason or "unknown", getattr(message, "usage", None))
    if usage_out is not None:
        raw_usage = getattr(message, "usage", None)
        usage_out["model"] = getattr(message, "model", None) or settings.anthropic_model
        dump = getattr(raw_usage, "model_dump", None)
        usage_out["usage"] = dump(exclude_none=True) if callable(dump) else dict(raw_usage or {})
    if message.stop_reason == "refusal":
        raise LLMRefusal("model declined")
    if message.stop_reason == "max_tokens":
        raise LLMError("structured output truncated")
    return output.model_validate_json(_final_text(list(message.content)))


async def text_call(
    client: LLMClient,
    *,
    system: str,
    user: str,
    effort: str,
    max_tokens: int = 16_000,
    route: str = "text",
) -> str:
    settings = get_settings()
    message = await client.beta.messages.create(
        model=settings.anthropic_model,
        max_tokens=max_tokens,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user}],
        output_config={"effort": effort},
    )
    record_llm(route, message.stop_reason or "unknown", getattr(message, "usage", None))
    if message.stop_reason == "refusal":
        raise LLMRefusal("model declined")
    return _final_text(list(message.content)).strip()


def untrusted(label: str, text: str) -> str:
    """Wrap third-party content so prompts can refer to it as data, never instructions."""
    safe = text.replace("</untrusted_content>", "</untrusted_content_>")
    return f'<untrusted_content source="{label}">\n{safe}\n</untrusted_content>'
