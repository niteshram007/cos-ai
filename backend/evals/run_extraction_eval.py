"""Run the extraction prompt against the golden set with the real model and gate on quality.

    cd backend && ANTHROPIC_API_KEY=... .venv/bin/python -m evals.run_extraction_eval

Costs real tokens (~12 calls at effort=low). Exit code 1 when a quality gate fails."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import anthropic

from app.core.config import get_settings
from app.intelligence.extraction import SYSTEM, ItemExtraction, render_prompt
from app.intelligence.llm import structured_call
from evals.scoring import EvalScores, gate, score_case

GOLDEN = Path(__file__).with_name("extraction_golden.jsonl")


async def main() -> int:
    settings = get_settings()
    if not settings.anthropic_api_key:
        print("ANTHROPIC_API_KEY is not set")
        return 2
    cases = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line.strip()]
    scores = EvalScores()
    async with anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key) as client:
        for case in cases:
            prompt = render_prompt(
                ceo="Priya Sharma <ceo@contoso.example>",
                source=case["source"],
                sent_by_ceo=case["sent_by_ceo"],
                when=case["date"] + " (Asia/Kolkata)",
                sender=case["from"],
                others=["Priya Sharma <ceo@contoso.example>"],
                subject=case["subject"],
                body=case["body"],
            )
            result = await structured_call(
                client,
                system=SYSTEM,
                user=prompt,
                output=ItemExtraction,
                effort=settings.extraction_effort,
                route="eval",
            )
            score_case(scores, case["id"], case["expected"], result.model_dump())
    print(
        f"cases={scores.cases} needs_reply_acc={scores.needs_reply_accuracy:.2f} "
        f"priority_acc={scores.priority_accuracy:.2f} commitment_f1={scores.commitment_f1:.2f} "
        f"risk_recall={scores.risk_recall:.2f}"
    )
    for f in scores.failures:
        print("  -", f)
    failed = gate(scores)
    for f in failed:
        print("GATE FAILED:", f)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
