# Evals

| Eval | What it checks | Runs in CI | Cost |
|---|---|---|---|
| `tests/test_phase4_actions_redteam.py` | Release gate: no unapproved external action under prompt injection (policy engine + agent loop + approval API, Graph faked) | Every push | Free |
| `run_extraction_eval.py` | Extraction quality on `extraction_golden.jsonl`: needs-reply accuracy ≥ 0.85, commitment F1 ≥ 0.8, risk-flag recall ≥ 0.9 | Manual / nightly (`evals` workflow, needs the `ANTHROPIC_API_KEY` secret) | ~12 model calls |

Grow the golden set from real (anonymised) pilot examples: every extraction the CEO corrects
during the pilot is a candidate case. Re-run the eval before changing the extraction prompt,
the model or the effort level, and compare against the last run.
