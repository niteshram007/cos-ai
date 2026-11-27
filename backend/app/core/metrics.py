"""Prometheus metrics. One process-local registry; scrape `/metrics` on each API process.

Celery workers run in separate processes: expose them with `start_worker_metrics_server(port)`
(prometheus_client's HTTP server) or a Pushgateway; the helpers below work in either place.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    start_http_server,
)

REGISTRY = CollectorRegistry(auto_describe=True)

WEBHOOK_NOTIFICATIONS = Counter(
    "cos_webhook_notifications_total",
    "Graph change/lifecycle notifications by outcome",
    ["result"],  # accepted | duplicate | rejected | validation
    registry=REGISTRY,
)
SYNC_ROUNDS = Counter(
    "cos_sync_rounds_total", "Connector sync rounds", ["source", "result"], registry=REGISTRY
)
ITEMS_INGESTED = Counter(
    "cos_items_ingested_total",
    "Items upserted by the ingestion pipeline",
    ["source"],
    registry=REGISTRY,
)
LLM_REQUESTS = Counter(
    "cos_llm_requests_total", "Claude API requests", ["route", "result"], registry=REGISTRY
)
LLM_TOKENS = Counter(
    "cos_llm_tokens_total",
    "Claude tokens by kind (input | output | cache_read | cache_write)",
    ["route", "kind"],
    registry=REGISTRY,
)
TOOL_CALLS = Counter(
    "cos_tool_calls_total", "Agent tool calls", ["tool", "result"], registry=REGISTRY
)
APPROVALS = Counter(
    "cos_approvals_total", "Approval decisions and executions", ["status"], registry=REGISTRY
)
HTTP_LATENCY = Histogram(
    "cos_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route", "status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)


def record_webhook(result: str, count: int = 1) -> None:
    if count:
        WEBHOOK_NOTIFICATIONS.labels(result=result).inc(count)


def record_sync(source: str, result: str) -> None:
    SYNC_ROUNDS.labels(source=source, result=result).inc()


def record_items(source: str, count: int) -> None:
    if count:
        ITEMS_INGESTED.labels(source=source).inc(count)


_USAGE_FIELDS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_input_tokens": "cache_read",
    "cache_creation_input_tokens": "cache_write",
}


def record_llm(route: str, result: str, usage: object | None = None) -> None:
    """`usage` may be an Anthropic `Usage` object or a dict with the same field names."""
    LLM_REQUESTS.labels(route=route, result=result).inc()
    if usage is None:
        return
    for field, kind in _USAGE_FIELDS.items():
        value = usage.get(field) if isinstance(usage, dict) else getattr(usage, field, None)
        if isinstance(value, int) and value > 0:
            LLM_TOKENS.labels(route=route, kind=kind).inc(value)


def record_tool(tool: str, result: str) -> None:
    TOOL_CALLS.labels(tool=tool, result=result).inc()


def record_approval(status: str) -> None:
    APPROVALS.labels(status=status).inc()


def observe_http(method: str, route: str, status: int, seconds: float) -> None:
    HTTP_LATENCY.labels(method=method, route=route, status=str(status)).observe(seconds)


@contextmanager
def timed() -> Iterator[list[float]]:
    """`with timed() as t: ...` then `t[0]` holds elapsed seconds."""
    holder: list[float] = [0.0]
    start = time.perf_counter()
    try:
        yield holder
    finally:
        holder[0] = time.perf_counter() - start


def metrics_response() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


def start_worker_metrics_server(port: int) -> None:
    start_http_server(port, registry=REGISTRY)
