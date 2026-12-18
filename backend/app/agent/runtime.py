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
# Preserved thinking: earlier thinking blocks are bound to the exact system/tools/history they
# were produced with. If an old conversation no longer matches (e.g. after an app update), drop
# the stale blocks instead of failing the request.
BINDING_BETA = "thinking-binding-controls-2026-08-01"
# Server-side context editing: once a conversation gets long, older tool results (documents
# read, web pages, searches) are cleared instead of being re-sent on every turn.
CONTEXT_BETA = "context-management-2025-06-27"
MAX_TOKENS = 32_000
# Anthropic-hosted research tools (run server-side; results come back in the same response).
WEB_TOOLS: list[dict[str, Any]] = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 5},
    {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 5},
]
MAX_JSON_RETRIES = 2
_PRE_FALLBACK_DROP = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}


def api_error_text(exc: anthropic.APIStatusError) -> str:
    """Anthropic's own error message (no secrets in it), or "" when the body has none."""
    body: dict[str, Any] = exc.body if isinstance(exc.body, dict) else {}
    err = body.get("error")
    return str(err.get("message") or "") if isinstance(err, dict) else ""


def api_error_message(exc: anthropic.APIStatusError) -> str:
    """What the person sees when the AI service refuses a request."""
    raw = api_error_text(exc)
    text = raw.lower()
    if text.startswith("model endpoint:"):
        detail = raw[16:].strip()[:200]
        return f"The AI model endpoint returned an error ({exc.status_code}): {detail}"
    if "credit balance" in text or "billing" in text:
        return (
            "The AI service is out of credit, so answers are paused. An administrator needs to "
            "add credit to the Anthropic account (Console → Plans & Billing)."
        )
    if exc.status_code in (401, 403):
        return "The AI service rejected this server's API key. An administrator needs to check it."
    if exc.status_code == 429:
        return "The AI service is busy right now. Please try again in a minute."
    if exc.status_code in (500, 502, 503, 529):
        return "The AI service is having trouble right now. Please try again shortly."
    return f"AI service error ({exc.status_code})."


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


def user_turn(
    text: str,
    timezone_name: str,
    now: datetime | None = None,
    situation: str | None = None,
    knowledge: str | None = None,
) -> dict[str, Any]:
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    now = (now or datetime.now(zone)).astimezone(zone)
    stamp = f"[Current time: {now.strftime('%A %d %B %Y, %H:%M')} {zone.key}]"
    if situation:
        stamp = f"{stamp}\n{situation}"
    if knowledge:
        # Long-term memory travels in the conversation (not the system prompt) so the cached,
        # thinking-bound prefix stays byte-stable when memory changes.
        stamp = f"{stamp}\n\n{knowledge}"
    return {"role": "user", "content": [{"type": "text", "text": f"{stamp}\n\n{text}"}]}


class ChatAgent:
    def __init__(
        self,
        client: LLMClient,
        settings: Settings,
        tools: list[Tool],
        *,
        model: str | None = None,
        effort: str | None = None,
        web_tools: bool | None = None,
        max_tokens: int | None = None,
        system: str | None = None,
    ) -> None:
        self._client = client
        self._settings = settings
        # Per-route overrides (see app.agent.router): a light model, lower effort, no web tools.
        self._model = model or settings.anthropic_model
        self._effort = effort or settings.chat_effort
        self._web = settings.agent_web_tools if web_tools is None else web_tools
        self._max_tokens = max_tokens or MAX_TOKENS
        self._system = system
        self._tools = {t.name: t for t in tools}
        self._tool_schemas = [t.api_schema() for t in tools]  # stable order → cacheable prefix

    def _request(self, ctx: ToolContext, messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = self._tool_schemas + (WEB_TOOLS if self._web else [])
        light = "haiku" in self._model  # small models: no server-side refusal fallbacks
        request: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "betas": [BINDING_BETA] if light else [FALLBACK_BETA, BINDING_BETA],
            "thinking": {
                "type": "adaptive",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            },
            "output_config": {"effort": self._effort},
            # Byte-stable for a conversation: everything that changes per turn (time,
            # situation, long-term memory) goes into the user turn instead.
            "system": [
                {
                    "type": "text",
                    "text": self._system or system_prompt(ctx.principal, ctx.microsoft_connected),
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": messages,
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            request["tools"] = tools
            request["betas"] = [*request["betas"], CONTEXT_BETA]
            request["context_management"] = {"edits": [{"type": "clear_tool_uses_20250919"}]}
        if not light:
            request["fallbacks"] = "default"
        return request

    async def _execute_computer(
        self, ctx: ToolContext, block: dict[str, Any], skip: bool
    ) -> tuple[dict[str, Any], bool]:
        """One computer-toolset member. Returns (tool_result, failed). Every result echoes
        toolset_name; after a failure the rest of the turn's computer calls are not run."""
        from app.taskengine.device_tools import NOT_EXECUTED, ComputerError, ComputerPending

        base = {"type": "tool_result", "tool_use_id": block["id"], "toolset_name": "computer"}
        member = str(block.get("name", ""))
        if skip:
            return {
                **base,
                "is_error": True,
                "content": [{"type": "text", "text": NOT_EXECUTED}],
            }, True
        if ctx.computer is None:
            text = "Computer control is not available for this task."
            return {**base, "is_error": True, "content": [{"type": "text", "text": text}]}, True
        raw = block.get("input")
        params: dict[str, Any] = raw if isinstance(raw, dict) else {}
        try:
            content = await ctx.computer(member, params)
            ok, failed = True, False
        except ComputerPending as exc:
            content, ok, failed = [{"type": "text", "text": str(exc)}], False, True
        except ComputerError as exc:
            content, ok, failed = [{"type": "text", "text": str(exc)}], False, True
        record_tool(f"computer.{member}", "ok" if ok else "error")
        await write_audit(
            ctx.db,
            action=f"agent.computer.{member}",
            actor_type="agent",
            actor_id="task" if ctx.task_id else "chat",
            principal_id=ctx.principal.id,
            details={
                "input": params,
                "ok": ok,
                "task_id": str(ctx.task_id) if ctx.task_id else None,
            },
        )
        return {**base, "content": content, **({} if ok else {"is_error": True})}, failed

    async def _execute(self, ctx: ToolContext, block: dict[str, Any]) -> dict[str, Any]:
        tool = self._tools.get(block.get("name", ""))
        result: dict[str, Any] = {"type": "tool_result", "tool_use_id": block["id"]}
        if tool is None:
            return {**result, "is_error": True, "content": f"Unknown tool {block.get('name')!r}"}
        try:
            # A savepoint per tool: a failing query rolls back only this tool's work, so the
            # conversation (and the rest of the turn) can still be saved. A tool that commits
            # its own work (actions, tasks) still does: that commits through the savepoint.
            async with ctx.db.begin_nested():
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
        attachments: list[tuple[dict[str, Any], dict[str, Any]]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Stream one user turn. Appends API messages to `history` and to `records` (for the
        caller to persist) as they are produced.

        `should_stop` (used by the task engine) is checked before every model call; a non-None
        return value ends the turn with a `stopped` event carrying that reason."""
        user = user_turn(
            user_text, ctx.principal.timezone, situation=ctx.situation, knowledge=ctx.knowledge
        )
        stored = user["content"]
        if attachments:
            # Claude reads the real blocks; the conversation stores small references instead
            # (expanded again on replay, see app.agent.conversations.load_history).
            user = {**user, "content": [a for a, _ in attachments] + user["content"]}
            stored = [r for _, r in attachments] + stored
        history.append(user)
        meta: dict[str, Any] = {"text": user_text}
        if ctx.knowledge_hash:
            meta["knowledge_hash"] = ctx.knowledge_hash
        if ctx.situation_hash:
            meta["situation_hash"] = ctx.situation_hash
        if attachments:
            meta["attachments"] = [
                {"id": r["document_id"], "filename": r["filename"]} for _, r in attachments
            ]
        records.append(TurnRecord("user", stored, visible=True, meta=meta))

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
                        elif event.type == "content_block_start" and getattr(
                            event.content_block, "type", None
                        ) in ("tool_use", "server_tool_use"):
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
                log.error(
                    "anthropic error",
                    extra={"status": exc.status_code, "reason": api_error_text(exc)[:300]},
                )
                yield AgentEvent("error", {"message": api_error_message(exc)})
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

            if message.stop_reason == "pause_turn":
                # A long server-tool turn (web search/fetch) paused; send it back to continue.
                continue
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
            computer_failed = False
            for block in tool_uses:  # sequential: tools share one DB session
                if block.get("toolset_name") == "computer":
                    result, failed = await self._execute_computer(ctx, block, computer_failed)
                    computer_failed = computer_failed or failed
                    results.append(result)
                else:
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
