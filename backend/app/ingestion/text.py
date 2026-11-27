"""Text clean-up for ingested content: HTML to text, quoted-reply and signature stripping."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

MAX_BODY_CHARS = 20_000

_BLOCK_TAGS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "hr"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    return html.unescape("".join(parser.parts))


# Markers that start quoted history in replies/forwards (Outlook, Gmail, Apple Mail, mobile).
_QUOTE_MARKERS = [
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.I),
    re.compile(r"^_{10,}\s*$"),
    re.compile(r"^On .{5,300}wrote:\s*$", re.I),
    re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}", re.I),
]
_OUTLOOK_HEADER = re.compile(r"^(From|De|Von):\s.+", re.I)
_OUTLOOK_HEADER_FOLLOW = re.compile(r"^(Sent|Date|Envoyé|Gesendet|To|Subject):\s", re.I)
_SIGNATURE_MARKERS = [
    re.compile(r"^--\s?$"),
    re.compile(r"^Sent from my (iPhone|iPad|Android|mobile)", re.I),
    re.compile(r"^Get Outlook for (iOS|Android)", re.I),
]


def strip_quoted_reply(text: str) -> str:
    """Keep only the newest message in a reply chain. Conservative: if nothing matches, return
    the text unchanged (the earlier messages are ingested as their own items anyway)."""
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if any(m.match(line) for m in _QUOTE_MARKERS) or line.startswith(">"):
            return "\n".join(lines[:i])
        if _OUTLOOK_HEADER.match(line):
            window = [ln.strip() for ln in lines[i + 1 : i + 5]]
            if any(_OUTLOOK_HEADER_FOLLOW.match(ln) for ln in window):
                return "\n".join(lines[:i])
        if any(m.match(line) for m in _SIGNATURE_MARKERS):
            return "\n".join(lines[:i])
    return text


def clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()[:MAX_BODY_CHARS]


def body_to_text(body: dict | None, *, strip_quotes: bool) -> str:
    if not body:
        return ""
    content = body.get("content") or ""
    if (body.get("contentType") or "").lower() == "html":
        content = html_to_text(content)
    content = clean_text(content)
    if strip_quotes:
        content = clean_text(strip_quoted_reply(content))
    return content
