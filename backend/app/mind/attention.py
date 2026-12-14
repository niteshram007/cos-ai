"""Attention: how much a noticed event matters, 0-100, with the reasons. Plain rules, no model.

Only events at or above `mind_think_threshold` reach the thought loop, so this is what keeps the
background mind cheap: most changes are noticed and logged without spending a token.
"""

from __future__ import annotations

from typing import Any

BASE: dict[str, int] = {
    "task.failed": 70,
    "task.awaiting_approval": 65,
    "task.paused": 50,
    "task.completed": 45,
    "task.started": 15,
    "approval.new": 60,
    "approval.waiting": 70,
    "commitment.overdue": 55,
    "meeting.soon": 50,
    "mail.important": 45,
    "document.new": 25,
    "device.online": 10,
    "device.offline": 20,
    "intention.due": 60,  # a self-check the mind set for itself came due
}
NOTICE = 40  # notice.<kind>: briefs, meeting prep, follow-through nudges, ...


def score(kind: str, data: dict[str, Any]) -> tuple[int, list[str]]:
    s = BASE.get(kind, NOTICE if kind.startswith("notice.") else 20)
    reasons = [kind]
    if kind == "task.paused" and "budget" in str(data.get("reason") or ""):
        s += 15
        reasons.append("ran out of budget")
    elif kind == "approval.waiting":
        hours = int(data.get("hours") or 0)
        if hours >= 24:
            s += 10
            reasons.append(f"waiting {hours}h")
    elif kind == "commitment.overdue" and data.get("direction") == "i_owe":
        s += 15
        reasons.append("the user owes this")
    elif kind == "meeting.soon":
        minutes = int(data.get("minutes") or 60)
        if minutes <= 15:
            s += 20
            reasons.append("starts within 15 min")
    elif kind == "mail.important":
        s = max(s, int(data.get("score") or 0))
        if data.get("priority") == "high":
            s += 10
            reasons.append("high priority")
        if data.get("needs_reply"):
            s += 10
            reasons.append("needs a reply")
        if data.get("risk_flags"):
            s += 10
            reasons.append("risk: " + ", ".join(data["risk_flags"][:3]))
    return max(0, min(100, s)), reasons
