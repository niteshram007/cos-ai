"""Redact secrets from text before it is sent to an LLM or written to logs.

Deliberately conservative: it targets values that are almost never needed for reasoning (card
numbers, one-time codes, passwords, bank account numbers, API keys) and leaves ordinary numbers,
dates, amounts and phone numbers alone.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

# 13-19 digits, optionally grouped by single spaces or dashes.
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")

# One-time codes: 4-8 digits within a short distance after a trigger word.
_OTP = re.compile(
    r"(?i)\b(otp|one[- ]time (?:pass(?:word|code)?|code)|verification code|security code|"
    r"passcode|auth(?:entication)? code|login code|2fa code|"
    r"(?<!zip )(?<!postal )(?<!area )(?<!country )(?<!pin )(?<!post )code)\b"
    r"(?P<sep>[^\d\n]{0,25}?)(?P<code>\d{4,8})\b"
)

# "password: hunter2", "pwd = x", "PIN: 1234", "passphrase is foo"
_PASSWORD = re.compile(
    r"(?i)\b(password|passwd|pwd|passphrase|pin)\b(?P<sep>\s*(?:[:=]|is)\s*)(?P<value>\S+)"
)

# IBAN: 2 letters, 2 check digits, 11-30 alphanumerics (optionally space-grouped).
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")

# Well-known API key shapes.
_API_KEYS = [
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}\b"),  # Anthropic / OpenAI style
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),  # GitHub tokens
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),  # Slack tokens
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),  # JWT
]

# Long opaque secrets: 32+ hex chars, or 40+ base64 chars that mix cases and digits.
_HEX_SECRET = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_B64_SECRET = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{40,}={0,2}(?![A-Za-z0-9+/_-])")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _card(m: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    if 13 <= len(digits) <= 19 and _luhn_ok(digits) and len(set(digits)) > 1:
        return REDACTED
    return m.group(0)


def _iban_ok(candidate: str) -> bool:
    s = candidate.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    rearranged = s[4:] + s[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


def _b64(m: re.Match[str]) -> str:
    s = m.group(0)
    # Require a mix of character classes so long words/paths/URLs slugs are left alone.
    classes = sum(bool(re.search(p, s)) for p in (r"[a-z]", r"[A-Z]", r"\d"))
    return REDACTED if classes == 3 else s


def redact_secrets(text: str) -> str:
    if not text:
        return text
    out = _PASSWORD.sub(lambda m: f"{m.group(1)}{m.group('sep')}{REDACTED}", text)
    out = _OTP.sub(lambda m: f"{m.group(1)}{m.group('sep')}{REDACTED}", out)
    for pattern in _API_KEYS:
        out = pattern.sub(REDACTED, out)
    out = _IBAN.sub(lambda m: REDACTED if _iban_ok(m.group(0)) else m.group(0), out)
    out = _CARD.sub(_card, out)
    out = _HEX_SECRET.sub(REDACTED, out)
    out = _B64_SECRET.sub(_b64, out)
    return out
