"""Split normalised items into retrieval chunks. Each chunk carries a short header (what, who,
when) so a chunk is understandable on its own in search results and in the model's context."""

from __future__ import annotations

from app.connectors.base import NormalizedItem

TARGET_CHARS = 3_000  # ≈ 750 tokens
OVERLAP_CHARS = 300


def _who(item: NormalizedItem, roles: tuple[str, ...], limit: int = 8) -> str:
    names = [p.name or p.email or "unknown" for p in item.people if p.role in roles]
    more = f" +{len(names) - limit}" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def header(item: NormalizedItem) -> str:
    when = item.occurred_at.strftime("%Y-%m-%d %H:%M UTC")
    if item.source in ("teams_chat", "teams_channel"):
        where = "Teams channel" if item.source == "teams_channel" else "Teams chat"
        return "\n".join(
            [
                f"{where}: {item.subject or '(untitled)'}",
                f"From: {_who(item, ('from',))}",
                f"Date: {when}",
            ]
        )
    if item.source == "transcript":
        return "\n".join(
            [
                f"Meeting transcript: {item.subject or '(untitled)'}",
                f"When: {when}",
                f"Speakers: {_who(item, ('speaker',), limit=12)}",
            ]
        )
    if item.source == "call":
        return "\n".join([f"Call: {item.subject or ''}", f"When: {when}"])
    if item.source == "calendar":
        end = f" – {item.ends_at.strftime('%H:%M UTC')}" if item.ends_at else ""
        parts = [
            f"Meeting: {item.subject or '(no title)'}",
            f"When: {when}{end}",
            f"Organizer: {_who(item, ('organizer',))}",
            f"Attendees: {_who(item, ('attendee',), limit=12)}",
        ]
        if item.extra.get("location"):
            parts.append(f"Location: {item.extra['location']}")
        return "\n".join(parts)
    return "\n".join(
        [
            f"Email: {item.subject or '(no subject)'}",
            f"From: {_who(item, ('from',))}",
            f"To: {_who(item, ('to', 'cc'))}",
            f"Date: {when}",
        ]
    )


def _split(text: str) -> list[str]:
    if len(text) <= TARGET_CHARS:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + TARGET_CHARS, len(text))
        if end < len(text):
            # Prefer a paragraph, then a sentence, then a word boundary.
            for sep in ("\n\n", "\n", ". ", " "):
                cut = text.rfind(sep, start + TARGET_CHARS // 2, end)
                if cut != -1:
                    end = cut + len(sep)
                    break
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - OVERLAP_CHARS, start + 1)
    return [c for c in chunks if c]


def chunk_item(item: NormalizedItem) -> list[str]:
    head = header(item)
    body = item.body_text or ""
    if not body:
        return [head]
    return [f"{head}\n\n{part}" for part in _split(body)]
