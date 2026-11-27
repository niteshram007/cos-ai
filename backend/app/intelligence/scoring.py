"""Importance score (0–100) for triage and proactive alerts. Deterministic and explainable:
the LLM supplies priority / needs-reply / category / risk flags; the rest is from relationships
and metadata."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

PRIORITY_POINTS = {"high": 40, "normal": 20, "low": 0}
ATTENTION_CATEGORIES = {"action_required", "decision_needed"}
KEY_ORG_KINDS = {"board", "investor", "customer"}


@dataclass
class ScoreInputs:
    priority: str
    needs_reply: bool
    category: str | None
    risk_flags: list[str]
    sender_is_vip: bool = False
    sender_org_kind: str | None = None
    sender_internal: bool = False
    importance_flag: str | None = None
    unread: bool = False
    nearest_due: date | None = None
    today: date | None = None
    reasons: list[str] = field(default_factory=list)


def importance_score(x: ScoreInputs) -> tuple[int, list[str]]:
    score = PRIORITY_POINTS.get(x.priority, 20)
    reasons = [f"priority {x.priority}"]
    if x.needs_reply:
        score += 20
        reasons.append("needs your reply")
    if x.category in ATTENTION_CATEGORIES:
        score += 10
        reasons.append(x.category.replace("_", " "))
    if x.category == "newsletter_or_automated":
        score -= 20
    if x.sender_is_vip:
        score += 25
        reasons.append("VIP sender")
    elif x.sender_org_kind in KEY_ORG_KINDS:
        score += 15
        reasons.append(f"{x.sender_org_kind} contact")
    elif x.sender_internal:
        score += 5
    if x.importance_flag == "high":
        score += 10
        reasons.append("marked important")
    if x.unread:
        score += 5
    if x.risk_flags:
        score += 10
        reasons.append("risk: " + ", ".join(x.risk_flags))
    if x.nearest_due and x.today and (x.nearest_due - x.today).days <= 2:
        score += 10
        reasons.append(f"due {x.nearest_due.isoformat()}")
    return max(0, min(100, score)), reasons
