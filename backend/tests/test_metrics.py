from types import SimpleNamespace

from app.core import metrics


def _value(name: str, **labels: str) -> float:
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


def test_counters_and_exposition():
    before = _value("cos_webhook_notifications_total", result="accepted")
    metrics.record_webhook("accepted", 3)
    metrics.record_webhook("rejected", 0)  # zero is a no-op
    assert _value("cos_webhook_notifications_total", result="accepted") == before + 3

    metrics.record_sync("mail", "ok")
    metrics.record_items("mail", 5)
    metrics.record_tool("search_memory", "ok")
    metrics.record_approval("approved")
    metrics.observe_http("GET", "/api/v1/mail/recent", 200, 0.05)
    assert _value("cos_items_ingested_total", source="mail") >= 5

    body, content_type = metrics.metrics_response()
    assert content_type.startswith("text/plain")
    text = body.decode()
    for name in (
        "cos_sync_rounds_total",
        "cos_tool_calls_total",
        "cos_approvals_total",
        "cos_http_request_duration_seconds_bucket",
    ):
        assert name in text


def test_llm_usage_from_object_and_dict():
    before = _value("cos_llm_tokens_total", route="chat", kind="cache_read")
    metrics.record_llm(
        "chat",
        "ok",
        SimpleNamespace(
            input_tokens=100,
            output_tokens=20,
            cache_read_input_tokens=900,
            cache_creation_input_tokens=None,
        ),
    )
    metrics.record_llm("chat", "ok", {"input_tokens": 1, "cache_read_input_tokens": 10})
    assert _value("cos_llm_tokens_total", route="chat", kind="cache_read") == before + 910
    assert _value("cos_llm_requests_total", route="chat", result="ok") >= 2


def test_timed():
    with metrics.timed() as t:
        pass
    assert t[0] >= 0.0
