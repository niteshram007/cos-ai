# ruff: noqa: E501
"""Cost-aware routing: send each message to the cheapest way of answering it well.

- local:    greetings, thank-yous and plain arithmetic are answered on the server (no AI call).
- light:    short general questions in a chat that hasn't used tools go to a small, fast model
            with no tools (about 40x cheaper per token than the full agent).
- standard: everything else goes to the full agent at medium effort.
- deep:     attachments, long requests, research, writing documents, or work on the user's
            computer get the full agent at high effort.

Confirmations ("ok", "yes", "go ahead") are never answered locally: mid-conversation they usually
mean "do what you proposed", which needs the full agent and its history.
"""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

Tier = Literal["local", "light", "standard", "deep"]

_GREETING = re.compile(
    r"^(hi|hello|hey|hiya|hey there|hello there|good (morning|afternoon|evening)|namaste)"
    r"( there)?( cos( ai)?)?[\s!.,🙂😊👋]*$",
    re.I,
)
_THANKS = re.compile(
    r"^(thanks|thank you|thank you so much|thanks a lot|many thanks|thx|ty|cheers)"
    r"[\s!.,🙏👍🙂😊]*$",
    re.I,
)
_TIME = re.compile(r"^(what('?s| is) the time|what time is it)( now)?[\s?!.]*$", re.I)
_DATE = re.compile(
    r"^(what('?s| is) (the date|today'?s date|the day)|what day is (it|today)|what('?s| is) today)( today)?[\s?!.]*$",
    re.I,
)
_WHO = re.compile(r"^(who are you|what are you|what can you do|what do you do)[\s?!.]*$", re.I)
_MATH_PREFIX = re.compile(r"^(what('?s| is)|calculate|compute|solve|=)\s*", re.I)
_MATH = re.compile(r"^[\d\s.+\-*/()%^x×÷]+$")
_DEEP = re.compile(
    r"\b(research|analy[sz]e|analysis|investigate|compare|strategy|strategic|plan(ning)?|"
    r"draft|write|rewrite|edit|polish|improve|create|build|generate|produce|design|"
    r"document|report|brief|memo|proposal|presentation|résumé|resume|cv|spreadsheet|"
    r"summari[sz]e|review|organi[sz]e|clean ?up|automate|on my (computer|laptop|pc|desktop|mac)|"
    r"task|step[- ]by[- ]step|in detail|thorough|deep dive)\b",
    re.I,
)
_DATA = re.compile(
    r"\b(my|me|mine|our|we|us|i)\b|\b(email|mail|inbox|calendar|meeting|schedule|remind|"
    r"approval|device|file|folder|library|document|memory|remember|forget|task|today|"
    r"tomorrow|yesterday|this week|latest|news|current|price|weather|search|look up|find|"
    # People questions ("who is Karim?") need the tools that know your contacts and mail.
    r"who|whom|whose|contact|colleague|person|people|team)\b",
    re.I,
)
_CONFIRM = re.compile(
    r"^(ok(ay)?|yes|yep|yeah|sure|go ahead|do it|please do|proceed|continue)\b", re.I
)

LIGHT_MAX_CHARS = 220
DEEP_MIN_CHARS = 600

_OPS: dict[type, Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


@dataclass(frozen=True)
class Route:
    tier: Tier
    reason: str
    reply: str | None = None  # set for local answers


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 12 or abs(left) > 1e6):
            raise ValueError("too large")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("unsupported")


def arithmetic(message: str) -> str | None:
    """'what is 2+2' -> '2 + 2 = 4'; None if it isn't plain arithmetic."""
    text = _MATH_PREFIX.sub("", message.strip().rstrip("?!. ")).strip()
    if (
        not text
        or len(text) > 80
        or not _MATH.match(text)
        or not re.search(r"\d\s*[-+*/%^x×÷]", text)
    ):
        return None
    expr = text.replace("^", "**").replace("×", "*").replace("÷", "/").replace("x", "*")
    try:
        value = _eval(ast.parse(expr, mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, TypeError):
        return None
    if isinstance(value, float):
        value = int(value) if value.is_integer() else round(value, 10)
    shown = re.sub(r"\s*([-+*/%])\s*", r" \1 ", text).strip()
    return f"{shown} = {value}"


def route(
    message: str,
    *,
    first_name: str,
    has_attachments: bool,
    history_has_tools: bool,
    new_conversation: bool,
    now_local: datetime | None = None,
) -> Route:
    text = message.strip()
    if has_attachments:
        return Route("deep", "attachments")
    if (answer := arithmetic(text)) is not None:
        return Route("local", "arithmetic", answer)
    if _GREETING.match(text):
        hello = re.match(r"good (morning|afternoon|evening)", text, re.I)
        opener = f"Good {hello.group(1).lower()}" if hello else "Hi"
        return Route("local", "greeting", f"{opener}, {first_name}. What should we work on?")
    if now_local is not None and _TIME.match(text):
        return Route("local", "time", f"It's {now_local:%H:%M} ({now_local.tzname()}).")
    if now_local is not None and _DATE.match(text):
        return Route("local", "date", f"Today is {now_local:%A, %d %B %Y}.")
    if _WHO.match(text):
        return Route(
            "local",
            "identity",
            "I'm COS AI, your chief of staff. I can talk things through, remember what matters to "
            "you, read and write documents, research the web, and run tasks on your computer. "
            "What should we start with?",
        )
    if _THANKS.match(text):
        return Route("local", "thanks", "You're welcome. Anything else I can take off your plate?")
    if len(text) >= DEEP_MIN_CHARS or _DEEP.search(text):
        return Route("deep", "substantial request")
    if _CONFIRM.match(text) and not new_conversation:
        return Route("standard", "confirmation in context")
    if len(text) <= LIGHT_MAX_CHARS and not _DATA.search(text) and not history_has_tools:
        return Route("light", "short general question")
    return Route("standard", "default")


def history_uses_tools(history: list[dict[str, Any]]) -> bool:
    for message in history:
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") in (
                    "tool_use",
                    "tool_result",
                    "server_tool_use",
                    "web_search_tool_result",
                    "web_fetch_tool_result",
                ):
                    return True
    return False
