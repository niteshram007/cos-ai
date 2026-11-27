import pytest

from app.core.redaction import REDACTED, redact_secrets


@pytest.mark.parametrize(
    "text",
    [
        "Card: 4111 1111 1111 1111 exp 12/27",
        "pay with 4111-1111-1111-1111",
        "Your verification code is 482913",
        "OTP: 9921",
        "Use one-time code 123456 to sign in",
        "password: Hunter2!",
        "the PIN is 4455",
        "IBAN GB82 WEST 1234 5698 7654 32 please",
        "key sk-ant-api03-abcdefghijklmnopQRSTUV1234",
        "AWS AKIAIOSFODNN7EXAMPLE leaked",
        "token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "hash 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "secret aGVsbG8gd29ybGQgdGhpcyBpcyBhIHNlY3JldCBrZXk9PT0xMjM0NTY3OA==",
    ],
)
def test_redacts_secrets(text):
    assert REDACTED in redact_secrets(text)


@pytest.mark.parametrize(
    "text",
    [
        "Revenue grew 12% to $4,500,000 in Q3 2026.",
        "Call me on +91 98450 12345 or (415) 555-0132.",
        "Meeting on 2026-11-27 at 10:30; invoice 100245 attached.",
        "Ship to 560001, PIN code 560001, zip code 94107.",
        "Order 1234567890123 shipped",  # 13 digits, fails Luhn
        "The password policy changes next week.",
        "Please review the code before Friday.",
        "https://contoso.sharepoint.com/sites/Finance/Shared%20Documents/Q3.xlsx",
        "Employee id 00012345, cost centre 4410.",
    ],
)
def test_leaves_ordinary_text(text):
    assert redact_secrets(text) == text


def test_keeps_surrounding_text():
    out = redact_secrets("Hi Priya, password: x9!k and the budget is 4.5M")
    assert out == f"Hi Priya, password: {REDACTED} and the budget is 4.5M"


def test_empty():
    assert redact_secrets("") == ""
