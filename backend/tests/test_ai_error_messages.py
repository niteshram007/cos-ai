"""What people see when the AI service refuses a request (instead of "AI service error (400)")."""

import anthropic
import httpx

from app.agent.runtime import api_error_message, api_error_text


def _error(status: int, message: str | None) -> anthropic.APIStatusError:
    response = httpx.Response(
        status, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    body = (
        {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
        if message
        else None
    )
    return anthropic.APIStatusError(message or "error", response=response, body=body)


CREDIT = (
    "Your credit balance is too low to access the Anthropic API. "
    "Please go to Plans & Billing to upgrade or purchase credits."
)


def test_out_of_credit_says_so() -> None:
    exc = _error(400, CREDIT)
    assert "credit balance" in api_error_text(exc)
    assert "out of credit" in api_error_message(exc)


def test_other_errors() -> None:
    assert "API key" in api_error_message(_error(401, "invalid x-api-key"))
    assert "busy" in api_error_message(_error(429, "rate limited"))
    assert "trouble" in api_error_message(_error(529, "Overloaded"))
    assert api_error_message(_error(400, "messages: something else")) == "AI service error (400)."
    assert api_error_message(_error(400, None)) == "AI service error (400)."
