"""Chat with an OpenAI-compatible endpoint (a locally hosted model: vLLM, Ollama, LM Studio,
llama.cpp server, or a hosted gateway) through the same interface the agent uses for Claude.

`OpenAICompatClient` offers `client.beta.messages.create(...)` and
`client.beta.messages.stream(...)` like `anthropic.AsyncAnthropic`, so `ChatAgent`
(app.agent.runtime) runs unchanged: requests are translated to
`POST <base_url>/chat/completions` and replies back to Messages-API blocks.

Translation, in short:
- the model is always the endpoint's own model (the `model` argument is ignored);
- Claude-only options (thinking, effort, betas, fallbacks, context management, prompt caching,
  server tools such as web search) are dropped;
- client tools become `tools: [{"type": "function", ...}]`; `tool_use` / `tool_result` blocks
  become assistant `tool_calls` and `role: "tool"` messages;
- attachments: text documents are inlined; PDFs and images are replaced by a short note (most
  local models read text only);
- `output_config.format` (JSON schema) becomes `response_format`;
- `<think>...</think>` reasoning that some local models emit is removed from the answer.

Replies are not streamed token by token: the whole answer arrives as one text event.
Errors are raised as `anthropic.APIStatusError` / `anthropic.APIConnectionError`, so callers
handle them the same way as Claude's.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import anthropic
import httpx
from pydantic import BaseModel

TIMEOUT = httpx.Timeout(300.0, connect=10.0)
MAX_TOKENS = 8_192
_THINK = re.compile(r"<think>.*?</think>\s*", re.S)


class TextBlock(BaseModel):
    type: str = "text"
    text: str


class ToolUseBlock(BaseModel):
    type: str = "tool_use"
    id: str
    name: str
    input: dict[str, Any]


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class Message(BaseModel):
    id: str
    type: str = "message"
    role: str = "assistant"
    model: str
    content: list[TextBlock | ToolUseBlock]
    stop_reason: str
    usage: Usage


def _sdk_request(url: str) -> Any:
    """The SDK's exceptions carry its own HTTP library's objects (httpx2 in anthropic 2.x)."""
    sdk_httpx = _sdk_http()
    return sdk_httpx.Request("POST", url)


def _sdk_response(status: int, url: str) -> Any:
    return _sdk_http().Response(status, request=_sdk_request(url))


def _sdk_http() -> Any:
    try:
        import httpx2

        return httpx2
    except ImportError:  # older SDKs use httpx itself
        return httpx


class _Event:
    def __init__(self, type_: str, **fields: Any) -> None:
        self.type = type_
        self.__dict__.update(fields)


def _text_of(content: Any) -> str:
    """Plain text of a tool result or message content (str or list of blocks)."""
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(block.get("text", ""))
        elif kind == "image":
            parts.append("[image not shown: this model reads text only]")
        elif kind == "document":
            parts.append(_document_text(block))
    return "\n".join(p for p in parts if p)


def _document_text(block: dict[str, Any]) -> str:
    title = block.get("title") or "attached document"
    source = block.get("source") or {}
    if source.get("type") == "text":
        return f"<document title={json.dumps(title)}>\n{source.get('data', '')}\n</document>"
    if source.get("type") == "content":
        return (
            f"<document title={json.dumps(title)}>\n{_text_of(source.get('content'))}\n</document>"
        )
    return f"[{title}: this model can't read this kind of file]"


def _system_text(system: Any) -> str:
    if isinstance(system, str):
        return system
    return "\n\n".join(b.get("text", "") for b in system or [] if isinstance(b, dict))


def to_openai_messages(system: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if text := _system_text(system).strip():
        out.append({"role": "system", "content": text})
    for message in messages:
        role, content = message.get("role"), message.get("content") or []
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "assistant":
            text = "".join(
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            )
            calls = [
                {
                    "id": b["id"],
                    "type": "function",
                    "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})},
                }
                for b in content
                if isinstance(b, dict) and b.get("type") == "tool_use"
            ]
            entry: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                entry["tool_calls"] = calls
            if text or calls:
                out.append(entry)
            continue
        # user turn: tool results first (they answer the previous assistant turn), then the rest
        rest = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                result = _text_of(block.get("content"))
                if block.get("is_error"):
                    result = f"Error: {result}"
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": block["tool_use_id"],
                        "content": result or "(empty)",
                    }
                )
            else:
                rest.append(block)
        if text := _text_of(rest).strip():
            out.append({"role": "user", "content": text})
    return out


def to_openai_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Client tools only; server tools (web search, ...) and toolsets have no equivalent."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema") or {"type": "object", "properties": {}},
            },
        }
        for t in tools or []
        if isinstance(t, dict) and "input_schema" in t and "name" in t
    ]


_STOP = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
}


def from_openai(body: dict[str, Any], model: str) -> Message:
    choice = (body.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    blocks: list[TextBlock | ToolUseBlock] = []
    text = _THINK.sub("", msg.get("content") or "").strip()
    if text:
        blocks.append(TextBlock(text=text))
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        blocks.append(
            ToolUseBlock(
                # Claude accepts only [A-Za-z0-9_-] ids if the conversation later moves to Claude.
                id=re.sub(r"[^A-Za-z0-9_-]", "_", call.get("id") or "")
                or f"call_{uuid.uuid4().hex[:16]}",
                name=fn.get("name", ""),
                input=args if isinstance(args, dict) else {"value": args},
            )
        )
    stop = _STOP.get(choice.get("finish_reason") or "stop", "end_turn")
    if any(isinstance(b, ToolUseBlock) for b in blocks):
        stop = "tool_use"
    usage = body.get("usage") or {}
    return Message(
        id=body.get("id") or f"msg_{uuid.uuid4().hex}",
        model=body.get("model") or model,
        content=blocks,
        stop_reason=stop,
        usage=Usage(
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        ),
    )


class _Stream:
    """`async with client.beta.messages.stream(...) as s: async for e in s: ...` for one reply."""

    def __init__(self, client: OpenAICompatClient, request: dict[str, Any]) -> None:
        self._client = client
        self._request = request
        self._message: Message | None = None

    async def __aenter__(self) -> _Stream:
        self._message = await self._client.complete(self._request)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    def __aiter__(self) -> Any:
        return self._events()

    async def _events(self) -> Any:
        assert self._message is not None
        for block in self._message.content:
            if isinstance(block, ToolUseBlock):
                yield _Event("content_block_start", content_block=block)
            else:
                yield _Event("text", text=block.text)

    async def get_final_message(self) -> Message:
        assert self._message is not None
        return self._message


class _Messages:
    def __init__(self, client: OpenAICompatClient) -> None:
        self._client = client

    async def create(self, **request: Any) -> Message:
        return await self._client.complete(request)

    def stream(self, **request: Any) -> _Stream:
        return _Stream(self._client, request)


class _Beta:
    def __init__(self, client: OpenAICompatClient) -> None:
        self.messages = _Messages(client)


# Base URLs whose servers refused `reasoning_effort: none` (asked without it from then on).
_NO_THINK_REJECTED: set[str] = set()


class OpenAICompatClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        *,
        tools: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.tools = tools
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(timeout=TIMEOUT, headers=headers, transport=transport)
        self.beta = _Beta(self)
        self.messages = self.beta.messages

    async def close(self) -> None:
        await self._http.aclose()

    def build(self, request: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(request.get("system"), request.get("messages") or []),
            "max_tokens": min(int(request.get("max_tokens") or MAX_TOKENS), MAX_TOKENS),
            "stream": False,
        }
        tools = to_openai_tools(request.get("tools")) if self.tools else []
        if tools:
            body["tools"] = tools
        fmt = (request.get("output_config") or {}).get("format") or {}
        if fmt.get("type") == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "output",
                    "schema": fmt.get("schema") or {},
                    "strict": True,
                },
            }
        return body

    async def complete(self, request: dict[str, Any]) -> Message:
        body = self.build(request)
        url = f"{self.base_url}/chat/completions"
        # Ask for no hidden reasoning: thinking models (Qwen 3.x, DeepSeek R1 on Ollama) otherwise
        # spend minutes "thinking" on CPU before a word of the reply. A server that rejects the
        # option is asked again without it, and remembered.
        no_think = self.base_url not in _NO_THINK_REJECTED
        if no_think:
            body["reasoning_effort"] = "none"
        try:
            response = await self._http.post(url, json=body)
            if no_think and response.status_code in (400, 422):
                _NO_THINK_REJECTED.add(self.base_url)
                body.pop("reasoning_effort", None)
                response = await self._http.post(url, json=body)
        except httpx.HTTPError as exc:
            raise anthropic.APIConnectionError(request=_sdk_request(url)) from exc
        if response.status_code >= 400:
            try:
                detail = response.json()
                err = detail.get("error") if isinstance(detail, dict) else None
                text = err.get("message") if isinstance(err, dict) else (err or str(detail))
            except ValueError:
                text = response.text
            raise anthropic.APIStatusError(
                f"model endpoint: {str(text)[:300]}",
                response=_sdk_response(response.status_code, url),
                body={
                    "error": {
                        "type": "endpoint_error",
                        "message": f"model endpoint: {str(text)[:300]}",
                    }
                },
            )
        try:
            return from_openai(response.json(), self.model)
        except (ValueError, AttributeError, TypeError) as exc:
            raise anthropic.APIStatusError(
                "model endpoint returned an unreadable reply",
                response=_sdk_response(502, url),
                body={"error": {"message": "model endpoint returned an unreadable reply"}},
            ) from exc
