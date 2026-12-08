"""Meeting analytics and a private speaking coach (master plan phase 4).

Computed from the transcript's "[mm:ss] Speaker: text" lines: no model call, no extra cost.
Private by default: a person opts in (preference `meeting_analytics`), the numbers appear only
on their own meeting pages and are never part of a shared report. There is deliberately no
emotion or sentiment scoring of people (EU AI Act; it also erodes trust): only observable
behaviour such as talk time, pace and questions asked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

_LINE = re.compile(r"^\[((?:\d+:)?\d{1,2}:\d{2})\] ([^:]{1,120}): (.*)$")
_WORD = re.compile(r"[\w']+")
# Words and phrases that are fillers almost regardless of context ("like" and "so" are not:
# too often meaningful).
FILLERS = (
    "um",
    "uh",
    "erm",
    "you know",
    "i mean",
    "kind of",
    "sort of",
    "basically",
    "actually",
    "literally",
)
_FILLER = re.compile(r"\b(" + "|".join(re.escape(f) for f in FILLERS) + r")\b", re.I)
WORDS_PER_SECOND = 2.5  # ~150 wpm, to estimate the length of the last turn
# A turn lasts until the next speaker starts, which includes pauses. Talk time is capped at what
# the words could take at a slow 72 wpm (+1 s), so silence isn't counted as talking. Pace can
# then only be under-estimated, so only "too fast" is flagged, never "too slow".
SLOWEST_WORDS_PER_SECOND = 1.2
MIN_SECONDS_FOR_PACE = 30


@dataclass
class _Turn:
    speaker: str
    start: int
    text: str
    seconds: float = 0.0


def _stamp(s: str) -> int:
    total = 0
    for part in s.split(":"):
        total = total * 60 + int(part)
    return total


def parse(text: str) -> list[_Turn]:
    turns = []
    for line in (text or "").splitlines():
        m = _LINE.match(line.strip())
        if m:
            turns.append(
                _Turn(speaker=m.group(2).strip(), start=_stamp(m.group(1)), text=m.group(3))
            )
    turns.sort(key=lambda t: t.start)
    return turns


def _durations(turns: list[_Turn], total_seconds: float | None) -> None:
    for i, t in enumerate(turns):
        words = len(_WORD.findall(t.text))
        estimate = words / WORDS_PER_SECOND
        if i + 1 < len(turns):
            span = max(0.0, turns[i + 1].start - t.start)
        elif total_seconds and total_seconds > t.start:
            span = min(total_seconds - t.start, max(estimate, 1.0))
        else:
            span = max(estimate, 1.0)
        t.seconds = min(span, words / SLOWEST_WORDS_PER_SECOND + 1.0)


def analyse(
    text: str,
    *,
    total_seconds: float | None = None,
    me: str | None = None,
    attendees: int | None = None,
    hourly_cost: float | None = None,
    scheduled_start: datetime | None = None,
    actual_start: datetime | None = None,
) -> dict[str, Any] | None:
    """Talk time and behaviour per speaker, meeting-level numbers, and coaching for `me`."""
    turns = parse(text)
    if not turns:
        return None
    _durations(turns, total_seconds)
    talked = sum(t.seconds for t in turns) or 1.0
    duration = max(total_seconds or 0.0, turns[-1].start + turns[-1].seconds)

    speakers: dict[str, dict[str, Any]] = {}
    for t in turns:
        s = speakers.setdefault(
            t.speaker,
            {
                "speaker": t.speaker,
                "seconds": 0.0,
                "words": 0,
                "turns": 0,
                "questions": 0,
                "longest": 0.0,
            },
        )
        s["seconds"] += t.seconds
        s["words"] += len(_WORD.findall(t.text))
        s["turns"] += 1
        s["questions"] += t.text.count("?")
        s["longest"] = max(s["longest"], t.seconds)
    rows = []
    for s in sorted(speakers.values(), key=lambda x: -x["seconds"]):
        rows.append(
            {
                "speaker": s["speaker"],
                "talk_seconds": round(s["seconds"]),
                "talk_share": round(s["seconds"] / talked, 3),
                "words": s["words"],
                "words_per_minute": round(s["words"] / (s["seconds"] / 60))
                if s["seconds"] >= MIN_SECONDS_FOR_PACE
                else None,
                "turns": s["turns"],
                "questions": s["questions"],
                "longest_turn_seconds": round(s["longest"]),
            }
        )
    longest = max(turns, key=lambda t: t.seconds)
    meeting: dict[str, Any] = {
        "duration_minutes": round(duration / 60, 1),
        "speakers": len(speakers),
        "questions": sum(s["questions"] for s in speakers.values()),
        "longest_monologue": {"speaker": longest.speaker, "seconds": round(longest.seconds)},
    }
    if scheduled_start and actual_start:
        late = (actual_start - scheduled_start).total_seconds() / 60
        meeting["late_start_minutes"] = round(late) if late >= 1 else 0
    if hourly_cost and hourly_cost > 0:
        people = max(attendees or 0, len(speakers))
        meeting["cost"] = round(people * duration / 3600 * hourly_cost)
        meeting["cost_people"] = people

    return {"speakers": rows, "meeting": meeting, "coach": coach(turns, me, meeting["speakers"])}


def coach(turns: list[_Turn], me: str | None, speaker_count: int) -> dict[str, Any] | None:
    """Private feedback for the person who recorded the meeting, from their own turns only."""
    if not me:
        return None
    mine = [t for t in turns if t.speaker == me]
    if not mine:
        return None
    seconds = sum(t.seconds for t in mine)
    words = sum(len(_WORD.findall(t.text)) for t in mine)
    fillers: dict[str, int] = {}
    for t in mine:
        for f in _FILLER.findall(t.text):
            fillers[f.lower()] = fillers.get(f.lower(), 0) + 1
    filler_count = sum(fillers.values())
    total = sum(t.seconds for t in turns) or 1.0
    share = seconds / total
    pace = round(words / (seconds / 60)) if seconds >= MIN_SECONDS_FOR_PACE else None
    longest = max(t.seconds for t in mine)
    per_100 = round(filler_count / words * 100, 1) if words else 0.0
    tips: list[str] = []
    if pace and pace > 170:
        tips.append(
            f"You spoke at about {pace} words a minute; slowing down a little helps people follow."
        )
    if per_100 > 3:
        top = ", ".join(f"“{k}”" for k, _ in sorted(fillers.items(), key=lambda kv: -kv[1])[:3])
        tips.append(f"About {per_100} filler words per 100 ({top}). Pausing instead works well.")
    if speaker_count >= 3 and share > 0.6:
        tips.append(
            f"You did {round(share * 100)}% of the talking; asking others first can surface more."
        )
    if longest > 180:
        tips.append(
            f"Your longest stretch ran {round(longest / 60)} minutes; "
            "check in with the room sooner."
        )
    return {
        "speaker": me,
        "talk_share": round(share, 3),
        "words_per_minute": pace,
        "fillers_per_100_words": per_100,
        "fillers": dict(sorted(fillers.items(), key=lambda kv: -kv[1])),
        "questions_asked": sum(t.text.count("?") for t in mine),
        "longest_turn_seconds": round(longest),
        "tips": tips,
    }
