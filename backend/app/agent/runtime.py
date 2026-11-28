"""Custom agent loop on the Claude Messages API (manual tool loop with streaming).

Why a manual loop rather than the SDK tool runner: we need per-call hooks for audit, citation
capture, persistence of every turn, and (Phase 4) the approval policy between selection and
execution.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anthropic

from app.agent.prompts import system_prompt
from app.agent.tools.registry import Tool, ToolContext, ToolInputError, run_tool
from app.audit.writer import write_audit
from app.core.config import Settings
from app.core.metrics import record_llm, record_tool

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16_000
MAX_JSON_RETRIES = 2
_PRE_FALLBACK_DROP = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}


class LLMClient(Protocol):
    """The subset of anthropic.AsyncAnthropic the agent uses (eases testing)."""

    @property
    def beta(self) -> Any: ...


@dataclass
class AgentEvent:
    type: str  # text | tool_start | tool_end | done | error
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnRecord:
    """A message to persist: role + API content blocks."""

    role: str
    content: list[dict[str, Any]]
    visible: bool
    meta: dict[str, Any] = field(default_factory=dict)


def dump_blocks(blocks: list[Any]) -> list[dict[str, Any]]:
    out = []
    for b in blocks:
        out.append(
            b.model_dump(mode="json", exclude_none=True) if hasattr(b, "model_dump") else dict(b)
        )
    return out


def echo_safe(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """After a mid-output server-side fallback, blocks the declined model produced before the
    final `fallback` block must not be echoed back (thinking/tool_use); keep text and the
    fallback block in place."""
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=None)
    if last is None:
        return blocks
    return [b for i, b in enumerate(blocks) if i >= last or b.get("type") not in _PRE_FALLBACK_DROP]


def active_tool_uses(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    return [b for i, b in enumerate(blocks) if i > last and b.get("type") == "tool_use"]


def user_turn(text: str, timezone_name: str, now: datetime | None = None) -> dict[str, Any]:
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    now = (now or datetime.now(zone)).astimezone(zone)
    stamp = f"[Current time: {now.strftime('%A %d %B %Y, %H:%M')} {zone.key}]"
    return {"role": "user", "content": [{"type": "text", "text": f"{stamp}\n\n{text}"}]}


class ChatAgent:
    def __init__(self, client: LLMClient, settings: Settings, tools: list[Tool]) -> None:
        self._client = client
        self._settings = settings
        self._tools = {t.name: t for t in tools}
        self._tool_schemas = [t.api_schema() for t in tools]  # stable order → cacheable prefix

    def _request(self, ctx: ToolContext, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "model": self._settings.anthropic_model,
            "max_tokens": MAX_TOKENS,
            "betas": [FALLBACK_BETA],
            "fallbacks": "default",
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self._settings.chat_effort},
            "system": [
                {
                    "type": "text",
                    "text": system_prompt(ctx.principal),
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "tools": self._tool_schemas,
            "messages": messages,
            "cache_control": {"type": "ephemeral"},
        }

    async def _execute(self, ctx: ToolContext, block: dict[str, Any]) -> dict[str, Any]:
        tool = self._tools.get(block.get("name", ""))
        result: dict[str, Any] = {"type": "tool_result", "tool_use_id": block["id"]}
        if tool is None:
            return {**result, "is_error": True, "content": f"Unknown tool {block.get('name')!r}"}
        try:
            content = await run_tool(tool, ctx, block.get("input"))
            ok = True
        except ToolInputError as exc:
            content, ok = str(exc), False
        except Exception:
            log.exception("tool failed", extra={"tool": tool.name})
            content, ok = json.dumps({"error": "tool_failed"}), False
        record_tool(tool.name, "ok" if ok else "error")
        await write_audit(
            ctx.db,
            action=f"agent.tool.{tool.name}",
            actor_type="agent",
            actor_id="chat",
            principal_id=ctx.principal.id,
            details={"input": block.get("input"), "ok": ok, "risk": tool.risk_level},
        )
        return {**result, "content": content, **({} if ok else {"is_error": True})}

    async def run(
        self,
        ctx: ToolContext,
        history: list[dict[str, Any]],
        user_text: str,
        records: list[TurnRecord],
        *,
        max_iterations: int | None = None,
        should_stop: Callable[[], Awaitable[str | None]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Stream one user turn. Appends API messages to `history` and to `records` (for the
        caller to persist) as they are produced.

        `should_stop` (used by the task engine) is checked before every model call; a non-None
        return value ends the turn with a `stopped` event carrying that reason."""
        user = user_turn(user_text, ctx.principal.timezone)
        history.append(user)
        records.append(TurnRecord("user", user["content"], visible=True, meta={"text": user_text}))

        json_retries = 0
        for _ in range(max_iterations or self._settings.chat_max_tool_iterations):
            if should_stop is not None and (reason := await should_stop()):
                yield AgentEvent("stopped", {"reason": reason})
                return
            try:
                async with self._client.beta.messages.stream(
                    **self._request(ctx, history)
                ) as stream:
                    async for event in stream:
                        if event.type == "text":
                            yield AgentEvent("text", {"text": event.text})
                        elif (
                            event.type == "content_block_start"
                            and getattr(event.content_block, "type", None) == "tool_use"
                        ):
                            yield AgentEvent("tool_start", {"name": event.content_block.name})
                    message = await stream.get_final_message()
                json_retries = 0
            except ValueError:
                # Tool input the SDK could not parse at all (eager input streaming). Re-issue.
                json_retries += 1
                if json_retries > MAX_JSON_RETRIES:
                    yield AgentEvent(
                        "error", {"message": "The model produced an invalid tool call."}
                    )
                    return
                continue
            except anthropic.APIStatusError as exc:
                record_llm("chat", "error")
                log.error("anthropic error", extra={"status": exc.status_code})
                yield AgentEvent("error", {"message": f"AI service error ({exc.status_code})."})
                return
            except anthropic.APIConnectionError:
                yield AgentEvent("error", {"message": "Could not reach the AI service."})
                return
            except Exception:
                log.exception("agent turn failed")
                record_llm("chat", "error")
                yield AgentEvent("error", {"message": "Something went wrong. Please try again."})
                return

            record_llm("chat", message.stop_reason or "unknown", getattr(message, "usage", None))
            blocks = echo_safe(dump_blocks(list(message.content)))
            history.append({"role": "assistant", "content": blocks})
            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            usage = getattr(message, "usage", None)
            records.append(
                TurnRecord(
                    "assistant",
                    blocks,
                    visible=bool(text.strip()),
                    meta={
                        "text": text,
                        "stop_reason": message.stop_reason,
                        "model": getattr(message, "model", None),
                        "usage": usage.model_dump(mode="json")  # type: ignore[union-attr]
                        if hasattr(usage, "model_dump")
                        else None,
                    },
                )
            )

            if message.stop_reason == "refusal":
                yield AgentEvent("error", {"message": "I can't help with that request."})
                return
            tool_uses = active_tool_uses(blocks)
            if message.stop_reason == "max_tokens":
                if tool_uses:
                    yield AgentEvent(
                        "error", {"message": "The response was cut off. Please retry."}
                    )
                    return
                break
            if not tool_uses:
                break

            results = []
            for block in tool_uses:  # sequential: tools share one DB session
                results.append(await self._execute(ctx, block))
                yield AgentEvent("tool_end", {"name": block.get("name")})
                while ctx.events:
                    kind, data = ctx.events.pop(0)
                    yield AgentEvent(kind, data)
            tool_turn = {"role": "user", "content": results}
            history.append(tool_turn)
            records.append(TurnRecord("user", results, visible=False))
        else:
            yield AgentEvent("text", {"text": "\n\n_(Stopped after the maximum number of steps.)_"})

        yield AgentEvent("done", {"citations": ctx.citations})
