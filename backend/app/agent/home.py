"""The chat home's four cards: daily brief, commitments, to-do and planner (2026-12-21).

Each card is built from the database with no AI call: a short preview for the home screen and a
compact text block the agent answers from when the person selects the card and submits. The same
builders back the agent's read tools (get_daily_brief, get_commitments, get_todo, get_planner),
so the model rarely needs several tool round-trips (each re-sends the whole prompt).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Brief,
    Commitment,
    Intention,
    ItemInsight,
    Person,
    Principal,
    SourceItem,
)
from app.memory.queries import events_between

Card = Literal["brief", "commitments", "todo", "planner"]
CARDS: tuple[Card, ...] = ("brief", "commitments", "todo", "planner")
TITLES: dict[Card, str] = {
    "brief": "Daily brief",
    "commitments": "Commitments",
    "todo": "To-do",
    "planner": "Planner",
}
MAX_LINES = 25
BRIEF_CHARS = 4_000
WORK_START, WORK_END = time(9, 0), time(18, 0)


@dataclass
class CardData:
    key: Card
    title: str
    count: int
    preview: list[str]  # up to 3 short lines for the home screen
    text: str  # what the agent reads
    empty: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def view(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "count": self.count,
            "preview": self.preview,
            "empty": self.empty,
            **self.extra,
        }


def zone_of(principal: Principal) -> ZoneInfo:
    try:
        return ZoneInfo(principal.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _due(d: date | None, today: date) -> str:
    if d is None:
        return ""
    if d < today:
        return f", overdue since {d:%d %b}"
    if d == today:
        return ", due today"
    if d == today + timedelta(days=1):
        return ", due tomorrow"
    return f", due {d:%a %d %b}"


async def _brief(db: AsyncSession, principal: Principal, today: date) -> CardData:
    b = await db.scalar(
        select(Brief)
        .where(Brief.principal_id == principal.id, Brief.kind == "daily")
        .order_by(Brief.brief_date.desc())
        .limit(1)
    )
    if b is None:
        return CardData(
            "brief",
            TITLES["brief"],
            0,
            ["No brief yet"],
            "DAILY BRIEF: none has been generated yet. Say so, and offer to summarise today "
            "from the planner, to-do and commitments instead.",
            empty=True,
        )
    content = b.content.strip()
    if len(content) > BRIEF_CHARS:
        content = content[:BRIEF_CHARS].rsplit("\n", 1)[0] + "\n[… shortened]"
    stale = b.brief_date != today
    lines = [
        ln.strip("#*- ").strip()
        for ln in b.content.splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    return CardData(
        "brief",
        TITLES["brief"],
        1,
        ([f"From {b.brief_date:%a %d %b}"] if stale else []) + lines[: 3 - stale],
        f"DAILY BRIEF ({b.brief_date:%A %d %B}"
        + (", not today's: say it may be out of date" if stale else "")
        + f"):\n{content}",
        extra={"date": b.brief_date.isoformat(), "stale": stale},
    )


async def _commitment_rows(
    db: AsyncSession, principal: Principal, direction: str | None = None
) -> list[tuple[Commitment, Person | None]]:
    q = (
        select(Commitment, Person)
        .outerjoin(Person, Person.id == Commitment.counterparty_person_id)
        .where(Commitment.principal_id == principal.id, Commitment.status == "open")
    )
    if direction:
        q = q.where(Commitment.direction == direction)
    rows = list(await db.execute(q))
    far = date.max
    rows.sort(key=lambda r: (r[0].due_date or far, r[0].created_at))
    return [(c, p) for c, p in rows]


def _who(c: Commitment, p: Person | None) -> str:
    return (p.display_name if p else None) or c.counterparty_name or "someone"


async def _commitments(db: AsyncSession, principal: Principal, today: date) -> CardData:
    rows = await _commitment_rows(db, principal)
    owe = [(c, p) for c, p in rows if c.direction == "i_owe"]
    owed = [(c, p) for c, p in rows if c.direction == "owed_to_me"]
    overdue = sum(1 for c, _ in rows if c.due_date and c.due_date < today)
    lines = ["COMMITMENTS (open):"]
    lines += ["You owe:"] + [
        f"- [id {c.id}] {c.description} (to {_who(c, p)}{_due(c.due_date, today)})"
        for c, p in owe[:MAX_LINES]
    ]
    lines += ["Owed to you:"] + [
        f"- [id {c.id}] {c.description} (from {_who(c, p)}{_due(c.due_date, today)})"
        for c, p in owed[:MAX_LINES]
    ]
    if len(owe) > MAX_LINES or len(owed) > MAX_LINES:
        lines.append(f"[{len(rows)} open in all; the most urgent are listed]")
    preview = [f"{len(owe)} you owe · {len(owed)} owed to you"] + (
        [f"{overdue} overdue"] if overdue else []
    )
    return CardData(
        "commitments",
        TITLES["commitments"],
        len(rows),
        preview,
        "\n".join(lines) if rows else "COMMITMENTS: none open.",
        empty=not rows,
        extra={"overdue": overdue},
    )


async def _todo(db: AsyncSession, principal: Principal, today: date, zone: ZoneInfo) -> CardData:
    owe = await _commitment_rows(db, principal, "i_owe")
    promises = list(
        await db.scalars(
            select(Intention)
            .where(
                Intention.principal_id == principal.id,
                Intention.status == "open",
                Intention.kind == "reminder",
            )
            .order_by(Intention.due_at.asc().nulls_last())
            .limit(MAX_LINES)
        )
    )
    since = datetime.now(timezone.utc) - timedelta(days=3)
    replies = list(
        await db.execute(
            select(ItemInsight, SourceItem)
            .join(SourceItem, SourceItem.id == ItemInsight.source_item_id)
            .where(
                ItemInsight.principal_id == principal.id,
                ItemInsight.needs_reply.is_(True),
                ItemInsight.handled.is_(False),
                SourceItem.is_deleted.is_(False),
                SourceItem.occurred_at >= since,
            )
            .order_by(ItemInsight.score.desc())
            .limit(10)
        )
    )
    lines = ["TO-DO:"]
    for c, p in owe[:MAX_LINES]:
        lines.append(
            f"- [todo {c.id}] {c.description}"
            + (f" (for {_who(c, p)})" if c.counterparty_person_id or c.counterparty_name else "")
            + _due(c.due_date, today).replace(", ", " — ", 1)
        )
    for i in promises:
        when = f" — at {i.due_at.astimezone(zone):%a %H:%M}" if i.due_at else ""
        lines.append(f"- [reminder {i.id}] {i.text}{when}")
    if replies:
        lines.append("Waiting for your reply (email):")
        for ins, item in replies:
            lines.append(
                f"- [item {item.id}] {item.subject or '(no subject)'}"
                + (f": {ins.summary}" if ins.summary else "")
            )
    count = len(owe) + len(promises) + len(replies)
    due_today = sum(1 for c, _ in owe if c.due_date and c.due_date <= today)
    preview = [f"{len(owe)} to do" + (f" · {due_today} due" if due_today else "")]
    if replies:
        preview.append(f"{len(replies)} emails waiting for a reply")
    if owe:
        preview.append(owe[0][0].description[:80])
    return CardData(
        "todo",
        TITLES["todo"],
        count,
        preview[:3],
        "\n".join(lines) if count else "TO-DO: nothing open.",
        empty=not count,
        extra={"replies": len(replies)},
    )


def _free_slots(
    events: list[SourceItem], day: date, zone: ZoneInfo, now: datetime
) -> list[tuple[datetime, datetime]]:
    start = datetime.combine(day, WORK_START, zone)
    end = datetime.combine(day, WORK_END, zone)
    if day == now.astimezone(zone).date():
        local = now.astimezone(zone)
        # Quarter-hour steps: the planner text (and the answer cache keyed on it) doesn't
        # change every minute.
        start = max(start, local.replace(minute=local.minute // 15 * 15, second=0, microsecond=0))
    busy = sorted(
        (e.occurred_at.astimezone(zone), (e.ends_at or e.occurred_at).astimezone(zone))
        for e in events
        if not e.extra.get("is_all_day") and e.extra.get("show_as") != "free"
    )
    slots, cursor = [], start
    for b_start, b_end in busy:
        if b_start > cursor and (b_start - cursor) >= timedelta(minutes=30):
            slots.append((cursor, min(b_start, end)))
        cursor = max(cursor, b_end)
    if end - cursor >= timedelta(minutes=30):
        slots.append((cursor, end))
    return [(a, b) for a, b in slots if b > a]


async def _planner(db: AsyncSession, principal: Principal, day: date, zone: ZoneInfo) -> CardData:
    now = datetime.now(timezone.utc)
    start = datetime.combine(day, time(0), zone)
    events = [
        e
        for e in await events_between(db, principal.id, start, start + timedelta(days=1))
        if not e.extra.get("is_cancelled")
    ]
    events.sort(key=lambda e: e.occurred_at)
    lines = [f"PLANNER for {day:%A %d %B} ({zone.key}):"]
    clashes = 0
    prev_end: datetime | None = None
    for e in events:
        s = e.occurred_at.astimezone(zone)
        f = (e.ends_at or e.occurred_at).astimezone(zone)
        clash = prev_end is not None and s < prev_end and not e.extra.get("is_all_day")
        clashes += clash
        resp = e.extra.get("response")
        when = "all day" if e.extra.get("is_all_day") else f"{s:%H:%M}-{f:%H:%M}"
        bits = [
            f"- [event {e.id}] {when} {e.subject or '(no title)'}",
            f"(your response: {resp})" if resp not in (None, "organizer", "accepted") else "",
            "[overlaps the previous meeting]" if clash else "",
            "[past]" if f <= now else "",
        ]
        lines.append(" ".join(b for b in bits if b))
        if not e.extra.get("is_all_day"):
            prev_end = max(prev_end or f, f)
    slots = _free_slots(events, day, zone, now)
    if slots:
        lines.append(
            "Free time (working hours): " + ", ".join(f"{a:%H:%M}-{b:%H:%M}" for a, b in slots)
        )
    else:
        lines.append("No free time left in working hours.")
    upcoming = [e for e in events if (e.ends_at or e.occurred_at) > now]
    nxt = upcoming[0] if upcoming else None
    preview = [f"{len(events)} meeting{'s' if len(events) != 1 else ''}"]
    if nxt is not None:
        preview.append(f"Next: {nxt.occurred_at.astimezone(zone):%H:%M} {nxt.subject or ''}"[:80])
    free = sum(((b - a) for a, b in slots), timedelta())
    mins = int(free.total_seconds() // 60)
    preview.append(f"{mins // 60} h {mins % 60:02d} min free")
    return CardData(
        "planner",
        TITLES["planner"],
        len(events),
        preview,
        "\n".join(lines) if events else "\n".join([lines[0], "No meetings.", lines[-1]]),
        empty=False,
        extra={"clashes": clashes},
    )


async def build_cards(
    db: AsyncSession,
    principal: Principal,
    keys: tuple[Card, ...] | list[Card] = CARDS,
    *,
    day: date | None = None,
) -> list[CardData]:
    zone = zone_of(principal)
    today = datetime.now(zone).date()
    out: list[CardData] = []
    for key in keys:
        if key == "brief":
            out.append(await _brief(db, principal, today))
        elif key == "commitments":
            out.append(await _commitments(db, principal, today))
        elif key == "todo":
            out.append(await _todo(db, principal, today, zone))
        elif key == "planner":
            out.append(await _planner(db, principal, day or today, zone))
    return out


def headline(cards: list[CardData]) -> str | None:
    """One line on what needs attention first, from the cards (no AI call)."""
    by = {c.key: c for c in cards}
    bits: list[str] = []
    if (c := by.get("commitments")) and c.extra.get("overdue"):
        n = c.extra["overdue"]
        bits.append(f"{n} overdue commitment{'s' if n != 1 else ''}")
    if (c := by.get("planner")) and c.extra.get("clashes"):
        n = c.extra["clashes"]
        bits.append(f"{n} meeting clash{'es' if n != 1 else ''} today")
    if (c := by.get("todo")) and c.extra.get("replies"):
        n = c.extra["replies"]
        bits.append(f"{n} email{'s' if n != 1 else ''} waiting for your reply")
    if not bits:
        return None
    return "Needs you first: " + ", ".join(bits) + "."


def context_block(cards: list[CardData]) -> str:
    """What the agent reads when the person selected cards on the home screen."""
    body = "\n\n".join(c.text for c in cards)
    return (
        "[The person selected these on the chat home; this is current data from the app. "
        "Answer from it as their chief of staff: lead with what matters most today, connect "
        "the pieces (a meeting that needs prep for a commitment, a reply that unblocks someone), "
        "flag clashes and overdue items, and end with up to three concrete next steps you can "
        "take for them (draft a reply, send a reminder, block time, add or tick off a to-do). "
        "Use the tools only for details this data doesn't have.]\n\n" + body
    )


def data_hash(cards: list[CardData]) -> str:
    return hashlib.sha256("\n\n".join(c.text for c in cards).encode()).hexdigest()[:32]


def parse_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value).strip())
    except ValueError:
        return None
