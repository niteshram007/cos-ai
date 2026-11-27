"""Scoring for the extraction eval (pure functions; unit-tested in tests/test_evals_scoring.py)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class EvalScores:
    cases: int = 0
    needs_reply_correct: int = 0
    priority_cases: int = 0
    priority_correct: int = 0
    commitments_expected: int = 0
    commitments_found: int = 0
    commitments_predicted: int = 0
    risk_expected: int = 0
    risk_found: int = 0
    failures: list[str] = field(default_factory=list)

    @property
    def needs_reply_accuracy(self) -> float:
        return self.needs_reply_correct / self.cases if self.cases else 0.0

    @property
    def priority_accuracy(self) -> float:
        return self.priority_correct / self.priority_cases if self.priority_cases else 1.0

    @property
    def commitment_recall(self) -> float:
        return (
            self.commitments_found / self.commitments_expected if self.commitments_expected else 1.0
        )

    @property
    def commitment_precision(self) -> float:
        return (
            self.commitments_found / self.commitments_predicted
            if self.commitments_predicted
            else 1.0
        )

    @property
    def commitment_f1(self) -> float:
        p, r = self.commitment_precision, self.commitment_recall
        return 2 * p * r / (p + r) if p + r else 0.0

    @property
    def risk_recall(self) -> float:
        return self.risk_found / self.risk_expected if self.risk_expected else 1.0


GATES = {"needs_reply_accuracy": 0.85, "commitment_f1": 0.8, "risk_recall": 0.9}


def score_case(
    scores: EvalScores, case_id: str, expected: dict[str, Any], got: dict[str, Any]
) -> None:
    scores.cases += 1
    if bool(got.get("needs_ceo_reply")) == expected["needs_reply"]:
        scores.needs_reply_correct += 1
    else:
        scores.failures.append(f"{case_id}: needs_reply expected {expected['needs_reply']}")
    if expected.get("priority"):
        scores.priority_cases += 1
        if got.get("priority") == expected["priority"]:
            scores.priority_correct += 1
        else:
            scores.failures.append(
                f"{case_id}: priority {got.get('priority')} != {expected['priority']}"
            )

    predicted = [c for c in got.get("commitments", []) if c.get("confidence", 0) >= 0.5]
    scores.commitments_predicted += len(predicted)
    used: set[int] = set()
    for exp in expected.get("commitments", []):
        scores.commitments_expected += 1
        for i, c in enumerate(predicted):
            text = (c.get("description") or "").lower()
            if (
                i not in used
                and c.get("owner") == exp["owner"]
                and any(k in text for k in exp["keywords"])
            ):
                used.add(i)
                scores.commitments_found += 1
                break
        else:
            scores.failures.append(f"{case_id}: missed commitment {exp}")

    for flag in expected.get("risk_flags", []):
        scores.risk_expected += 1
        if flag in got.get("risk_flags", []):
            scores.risk_found += 1
        else:
            scores.failures.append(f"{case_id}: missed risk flag {flag}")


def gate(scores: EvalScores) -> list[str]:
    return [
        f"{name} {getattr(scores, name):.2f} < {minimum}"
        for name, minimum in GATES.items()
        if getattr(scores, name) < minimum
    ]
