import json
from pathlib import Path
from typing import get_args

from app.intelligence.extraction import RiskFlag
from evals.scoring import EvalScores, gate, score_case


def test_golden_set_is_well_formed():
    lines = (
        (Path(__file__).parents[1] / "evals" / "extraction_golden.jsonl").read_text().splitlines()
    )
    cases = [json.loads(line) for line in lines if line.strip()]
    assert len(cases) >= 12 and len({c["id"] for c in cases}) == len(cases)
    flags = set(get_args(RiskFlag))
    for c in cases:
        assert set(c["expected"]["risk_flags"]) <= flags


def test_scoring_and_gates():
    s = EvalScores()
    expected = {
        "needs_reply": True,
        "priority": "high",
        "commitments": [{"owner": "ceo", "keywords": ["pricing"]}],
        "risk_flags": ["credential_request"],
    }
    good = {
        "needs_ceo_reply": True,
        "priority": "high",
        "commitments": [{"owner": "ceo", "description": "Send revised pricing", "confidence": 0.9}],
        "risk_flags": ["credential_request"],
    }
    score_case(s, "a", expected, good)
    assert (s.needs_reply_accuracy, s.commitment_f1, s.risk_recall) == (1.0, 1.0, 1.0) and gate(
        s
    ) == []
    bad = {
        "needs_ceo_reply": False,
        "priority": "low",
        "commitments": [{"owner": "other", "description": "x", "confidence": 0.9}],
        "risk_flags": [],
    }
    score_case(s, "b", expected, bad)
    assert s.needs_reply_accuracy == 0.5 and s.risk_recall == 0.5
    assert any("needs_reply_accuracy" in g for g in gate(s))
