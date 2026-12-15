"""Focus: the few situations the mind attends to now (a "global workspace"). Plain code.

Every pulse the open situations (app.mind.situations) compete for FOCUS_SLOTS places:

    score = salience/100 x urgency x goal x novelty

- urgency: a meeting starting within 15 min (x1.5) or the hour (x1.25), something the person
  owes that is overdue or an approval waiting a day (x1.2), a failed task (x1.1);
- goal: the situation touches a standing goal (app.mind.goals) (x1.3);
- novelty: halves every NOVELTY_HALF_LIFE since the situation last changed, down to
  NOVELTY_FLOOR, so a situation that has been sitting there makes way for new ones and comes
  back when something about it changes.

A situation already in focus keeps its place unless another beats it by INCUMBENT (no
flapping). Situations scoring under FOCUS_MIN never take a slot.

Only what is in focus is thought about (rules and model), can alert, and is listed in the chat
agent's situation block; the rest waits in the background and can come back into focus.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.mind.goals import Goal, touched
from app.mind.situations import Bound

FOCUS_SLOTS = 4
FOCUS_MIN = 0.2
INCUMBENT = 1.15
NOVELTY_HALF_LIFE = timedelta(hours=6)
NOVELTY_FLOOR = 0.4
GOAL_FACTOR = 1.3


def _urgency(sit: Bound, now: datetime) -> tuple[float, str | None]:
    best, why = 1.0, None
    for e in sit.events:
        d = e.data or {}
        u, w = 1.0, None
        if e.kind == "meeting.soon":
            try:
                starts = datetime.fromisoformat(str(d.get("starts_at")))
                minutes = (starts - now).total_seconds() / 60
            except ValueError:
                minutes = float(d.get("minutes") or 60)
            if 0 <= minutes <= 15:
                u, w = 1.5, "a meeting starts within 15 min"
            elif 0 <= minutes <= 60:
                u, w = 1.25, "a meeting starts within the hour"
        elif e.kind == "commitment.overdue" and d.get("direction") == "i_owe":
            u, w = 1.2, "you owe something overdue"
        elif e.kind == "approval.waiting" and int(d.get("hours") or 0) >= 24:
            u, w = 1.2, "an approval has waited a day"
        elif e.kind == "task.failed":
            u, w = 1.1, "a task failed"
        if u > best:
            best, why = u, w
    return best, why


def _novelty(sit: Bound, now: datetime) -> float:
    changed = sit.row.updated_at or sit.row.opened_at or now
    age = max(0.0, (now - changed).total_seconds())
    return max(NOVELTY_FLOOR, 0.5 ** (age / NOVELTY_HALF_LIFE.total_seconds()))


def assess(sit: Bound, goals: list[Goal], now: datetime) -> dict[str, Any]:
    """The focus score of one situation and what it is made of."""
    salience = sit.row.salience
    urgency, urgent_why = _urgency(sit, now)
    hit = touched(sit.row.refs or [], goals)
    goal = GOAL_FACTOR if hit else 1.0
    novelty = _novelty(sit, now)
    score = salience / 100 * urgency * goal * novelty
    reasons = [f"importance {salience}"]
    if urgent_why:
        reasons.append(urgent_why)
    if hit:
        reasons.append("touches " + "; ".join(g.label for g in hit[:2]))
    if novelty < 0.99:
        reasons.append("nothing new for a while" if novelty <= NOVELTY_FLOOR else "fading")
    else:
        reasons.append("just changed")
    return {
        "score": round(score, 3),
        "salience": salience,
        "urgency": urgency,
        "goal": goal,
        "novelty": round(novelty, 3),
        "goals": [g.label for g in hit[:3]],
        "reasons": reasons,
    }


def choose(situations: list[Bound], goals: list[Goal], now: datetime) -> list[Bound]:
    """Rank the situations, give the top FOCUS_SLOTS a place, and record on each row its score
    and why. Returns the focused situations, best first."""
    scored = []
    for sit in situations:
        why = assess(sit, goals, now)
        incumbent = sit.row.focus_rank is not None
        rank_score = why["score"] * (INCUMBENT if incumbent else 1.0)
        scored.append((rank_score, why, sit))
    scored.sort(key=lambda x: (-x[0], -x[2].row.salience, str(x[2].row.id)))
    focus: list[Bound] = []
    for _rank, why, sit in scored:
        row = sit.row
        if len(focus) < FOCUS_SLOTS and why["score"] >= FOCUS_MIN:
            focus.append(sit)
            if row.focus_rank is None:
                row.focused_at = now
            row.focus_rank = len(focus)
        else:
            row.focus_rank = None
            row.focused_at = None
        row.focus_score = why["score"]
        row.why = why
    return focus
