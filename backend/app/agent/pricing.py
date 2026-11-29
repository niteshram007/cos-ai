"""Token prices (USD per million tokens) for the usage meter. Estimates for the user's
awareness, not billing: the Claude Console is the source of truth."""

from __future__ import annotations

from typing import Any

# model prefix -> (input, output, cache read, cache write)
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
DEFAULT = PRICES["claude-opus-5-5"]


def price(model: str | None) -> tuple[float, float, float, float]:
    for prefix, p in PRICES.items():
        if model and model.startswith(prefix):
            return p
    return DEFAULT


def cost(model: str | None, usage: dict[str, Any] | None) -> float:
    if not usage:
        return 0.0
    p_in, p_out, p_read, p_write = price(model)
    return (
        int(usage.get("input_tokens") or 0) * p_in
        + int(usage.get("output_tokens") or 0) * p_out
        + int(usage.get("cache_read_input_tokens") or 0) * p_read
        + int(usage.get("cache_creation_input_tokens") or 0) * p_write
    ) / 1_000_000
