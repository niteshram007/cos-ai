"""The reasoner: thoughts from situations by plain rules. No model, no cost, same answer every time.

It always runs, so the mind thinks even with no model configured or once the model's daily
budget is spent; when a model is available it adds to these thoughts (app.mind.loop).

Rules look inside one situation (app.mind.situations) at a time:

- meeting_owes: a meeting soon with someone you owe something overdue (or who owes you).
- meeting_mail: a meeting soon with someone whose important mail still needs your reply.
- stuck_task: a task waiting on an approval that has been pending for hours.
- pile_up: three or more important emails from the same person or organisation.
- Single facts worth a note on their own: something you owe that is overdue, something owed to
  you, a failed task, a task paused for budget, an approval waiting long, flagged mail.
- busy: a situation with several kinds of thing going on that no rule above explained.

Each idea carries a key naming the rule and the things it is about. The loop skips an idea
whose key it already turned into a thought within REPEAT_AFTER; keys that encode a level
(waiting a day rather than hours) let a worsening situation be noted again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Literal

from app.db.models import AwarenessEvent
from app.mind.situations import Bound

REPEAT_AFTER = timedelta(hours=24)
Kind = Literal["observation", "concern", "intention", "question"]


@dataclass
class Idea:
    rule: str
    key: str
    kind: Kind
    text: str
    salience: int
    confidence: float
    event_ids: list[int]
    alert: bool = False
    alert_title: str = ""
    situation: Bound | None = field(default=None, repr=False)


def _q(s: str | None, n: int = 90) -> str:
    s = " ".join((s or "").split())
    return "“" + (s if len(s) <= n else s[: n - 1].rstrip() + "…") + "”"


def _local_time(iso: str | None, tz: tzinfo) -> str:
    try:
        return datetime.fromisoformat(str(iso)).astimezone(tz).strftime("%H:%M")
    except ValueError:
        return "soon"


def _due(iso: str | None, today: date) -> tuple[str, int]:
    """("12 Dec", days overdue) for an ISO date; ("", 0) if missing."""
    try:
        d = date.fromisoformat(str(iso))
    except ValueError:
        return "", 0
    return f"{d.day} {d.strftime('%b')}", (today - d).days


def _people(e: AwarenessEvent) -> set[str]:
    return {r for r in e.refs or [] if r.startswith(("person:", "name:"))}


def _link(a: AwarenessEvent, b: AwarenessEvent) -> tuple[set[str], float]:
    """Shared person references and how sure the link is (an id beats a matching name)."""
    shared = _people(a) & _people(b)
    if any(r.startswith("person:") for r in shared):
        return shared, 0.9
    return shared, 0.75 if shared else 0.0


def _who(refs: set[str], labels: dict[str, str], fallback: str = "them") -> str:
    for prefix in ("person:", "name:"):
        for r in sorted(refs):
            if r.startswith(prefix) and labels.get(r):
                return labels[r]
    return fallback


def _ref(e: AwarenessEvent, prefix: str) -> str:
    return next((r for r in e.refs or [] if r.startswith(prefix)), f"event:{e.id}")


def _hours(e: AwarenessEvent) -> int:
    try:
        return int(e.data.get("hours") or 0)
    except (TypeError, ValueError):
        return 0


def reason(situations: list[Bound], now: datetime, tz: tzinfo) -> list[Idea]:
    """Ideas for every situation, most important first. Pure: no I/O."""
    ideas: list[Idea] = []
    for sit in situations:
        found = _situation(sit, now, tz)
        for idea in found:
            idea.situation = sit
        ideas.extend(found)
    ideas.sort(key=lambda i: (-i.salience, -i.confidence, i.key))
    return ideas


def _situation(sit: Bound, now: datetime, tz: tzinfo) -> list[Idea]:
    by_kind: dict[str, list[AwarenessEvent]] = {}
    for e in sit.events:
        by_kind.setdefault(e.kind, []).append(e)
    labels = sit.labels
    today = now.astimezone(tz).date()
    out: list[Idea] = []
    covered: set[int] = set()  # events a combined rule already explained

    meetings = by_kind.get("meeting.soon", [])
    owed = by_kind.get("commitment.overdue", [])
    mails = by_kind.get("mail.important", [])

    # meeting_owes / meeting_mail: what to settle before a meeting with someone.
    for m in meetings:
        minutes = int(m.data.get("minutes") or 0)
        at = _local_time(m.data.get("starts_at"), tz)
        for c in owed:
            shared, conf = _link(m, c)
            if not shared:
                continue
            who = _who(shared, labels, c.data.get("who") or "them")
            due, days = _due(c.data.get("due"), today)
            key = f"meeting_owes:{_ref(m, 'meeting:')}:{_ref(c, 'commitment:')}"
            if c.data.get("direction") == "i_owe":
                out.append(
                    Idea(
                        "meeting_owes",
                        key,
                        "concern",
                        f"You meet {who} at {at} (in {minutes} min) and still owe them "
                        f"{_q(c.subject)}" + (f", due {due}." if due else "."),
                        90 if minutes <= 15 else 85,
                        conf,
                        [m.id, c.id],
                        alert=True,
                        alert_title=f"Before your {at} meeting: you owe {who}"[:80],
                    )
                )
            else:
                out.append(
                    Idea(
                        "meeting_owes",
                        key,
                        "intention",
                        f"{who} owes you {_q(c.subject)}"
                        + (f" (due {due})" if due else "")
                        + f"; you meet them at {at}, a chance to ask.",
                        65,
                        conf,
                        [m.id, c.id],
                    )
                )
            covered.update({m.id, c.id})
        for mail in mails:
            if not mail.data.get("needs_reply"):
                continue
            shared, conf = _link(m, mail)
            if not shared:
                continue
            who = _who(shared, labels, mail.data.get("from") or "them")
            out.append(
                Idea(
                    "meeting_mail",
                    f"meeting_mail:{_ref(m, 'meeting:')}:{_ref(mail, 'item:')}",
                    "concern",
                    f"{who}'s email {_q(mail.subject, 70)} still needs a reply, and you meet "
                    f"them at {at} (in {minutes} min).",
                    80 if minutes <= 15 else 75,
                    conf,
                    [m.id, mail.id],
                    alert=True,
                    alert_title=f"Unanswered email from {who} before your {at} meeting"[:80],
                )
            )
            covered.update({m.id, mail.id})

    # stuck_task: a task waiting on an approval that is itself waiting.
    for t in by_kind.get("task.awaiting_approval", []) + by_kind.get("task.paused", []):
        task_ref = _ref(t, "task:")
        for a in by_kind.get("approval.waiting", []):
            if task_ref not in (a.refs or []):
                continue
            hours = _hours(a)
            day = hours >= 24
            out.append(
                Idea(
                    "stuck_task",
                    f"stuck_task:{task_ref}:{_ref(a, 'approval:')}:{'day' if day else 'hours'}",
                    "concern",
                    f"{_q(t.subject, 70)} has been stuck for {hours}h waiting for your "
                    f"approval of {_q(a.subject, 70)}.",
                    80 if day else 70,
                    0.95,
                    [t.id, a.id],
                    alert=day,
                    alert_title=f"A task has waited {hours}h for your approval"[:80],
                )
            )
            covered.update({t.id, a.id})

    # pile_up: several important emails from the same person or organisation.
    if len(mails) >= 3:
        counts: dict[str, list[AwarenessEvent]] = {}
        for mail in mails:
            for r in set(mail.refs or []):
                if r.startswith(("person:", "org:")):
                    counts.setdefault(r, []).append(mail)
        piles = sorted(
            ((r, ms) for r, ms in counts.items() if len(ms) >= 3),
            key=lambda x: (-len(x[1]), x[0].startswith("org:")),
        )
        if piles:
            r, ms = piles[0]
            who = labels.get(r, "one sender")
            out.append(
                Idea(
                    "pile_up",
                    f"pile_up:{r}:{len(ms)}",
                    "concern",
                    f"{len(ms)} important emails from {who} are waiting; the latest is "
                    f"{_q(max(ms, key=lambda x: x.id).subject, 70)}.",
                    min(85, 65 + 5 * len(ms)),
                    0.9,
                    [x.id for x in ms],
                )
            )
            covered.update(x.id for x in ms)

    # Single facts worth a note on their own.
    for e in sit.events:
        if e.id in covered:
            continue
        idea = _single(e, labels, today)
        if idea is not None:
            out.append(idea)
            covered.add(e.id)

    # busy: several kinds of thing going on around one person or organisation, unexplained.
    kinds = {e.kind for e in sit.events}
    if (
        not out
        and len(sit.events) >= 3
        and len(kinds) >= 2
        and sit.row.title != sit.events[0].subject
    ):
        names = {
            "meeting.soon": "a meeting soon",
            "mail.important": "important email",
            "commitment.overdue": "an overdue commitment",
            "approval.new": "an approval",
            "approval.waiting": "a waiting approval",
            "document.new": "a new document",
        }
        what = sorted({names.get(k, k.split(".")[0]) for k in kinds})
        out.append(
            Idea(
                "busy",
                f"busy:{sit.row.id}:{len(sit.events)}",
                "observation",
                f"Several things involve {sit.row.title} right now: " + ", ".join(what) + ".",
                max(50, sit.row.salience - 10),
                0.7,
                [e.id for e in sit.events][:15],
            )
        )
    return out


def _single(e: AwarenessEvent, labels: dict[str, str], today: date) -> Idea | None:
    d = e.data or {}
    if e.kind == "commitment.overdue":
        who = _who(_people(e), labels, d.get("who") or "someone")
        due, days = _due(d.get("due"), today)
        since = f", overdue since {due}" + (f" ({days} days)" if days > 1 else "") if due else ""
        if d.get("direction") == "i_owe":
            return Idea(
                "owe_overdue",
                f"owe_overdue:{_ref(e, 'commitment:')}",
                "concern",
                f"You owe {who} {_q(e.subject)}{since}.",
                75 if days >= 3 else 70,
                0.9,
                [e.id],
            )
        return Idea(
            "owed_overdue",
            f"owed_overdue:{_ref(e, 'commitment:')}",
            "intention",
            f"{who} owes you {_q(e.subject)}{since}. Worth a nudge.",
            55,
            0.9,
            [e.id],
        )
    if e.kind == "task.failed":
        detail = " ".join(str(d.get("detail") or "").split())[:160]
        return Idea(
            "task_failed",
            f"task_failed:{_ref(e, 'task:')}:{d.get('attempts') or 0}",
            "concern",
            f"{_q(e.subject, 70)} failed" + (f": {detail}." if detail else "."),
            75 if int(d.get("attempts") or 0) >= 2 else 70,
            0.95,
            [e.id],
        )
    if e.kind == "task.paused" and "budget" in str(d.get("reason") or ""):
        return Idea(
            "task_budget",
            f"task_budget:{_ref(e, 'task:')}",
            "concern",
            f"{_q(e.subject, 70)} stopped: it ran out of budget and needs your go-ahead to "
            "continue.",
            65,
            0.95,
            [e.id],
        )
    if e.kind == "approval.waiting":
        hours = _hours(e)
        if hours < 4:
            return None
        day = hours >= 24
        return Idea(
            "approval_waiting",
            f"approval_waiting:{_ref(e, 'approval:')}:{'day' if day else 'hours'}",
            "concern",
            f"{_q(e.subject, 80)} has waited {hours}h for your approval.",
            70 if day else 60,
            0.95,
            [e.id],
        )
    if e.kind == "mail.important" and d.get("risk_flags"):
        sender = d.get("from")
        flags = ", ".join(str(f) for f in d["risk_flags"][:3])
        return Idea(
            "flagged_mail",
            f"flagged_mail:{_ref(e, 'item:')}",
            "concern",
            f"{_q(e.subject, 70)}"
            + (f" from {sender}" if sender else "")
            + f" is flagged: {flags}.",
            max(60, min(90, e.salience)),
            0.8,
            [e.id],
        )
    return None
