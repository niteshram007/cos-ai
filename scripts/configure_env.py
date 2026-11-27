#!/usr/bin/env python3
"""Create or update .env for testing against a Microsoft 365 test tenant.

Secrets are typed with hidden input and written only to .env (mode 600); they are never
printed. Existing .env values are kept as defaults and the old file is backed up.

Usage:
    python3 scripts/configure_env.py              # interactive
    python3 scripts/configure_env.py --set KEY=VALUE [--set ...] --non-interactive

Values can also be preset through environment variables named COS_PRESET_<KEY>
(used by scripts/setup-entra-app.sh so the client secret never appears on screen).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import os
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
EXAMPLE = ROOT / ".env.example"

TEST_SCOPES = ",".join(
    [
        "User.Read",
        "User.ReadBasic.All",
        "People.Read",
        "Mail.ReadWrite",
        "Mail.Send",
        "Calendars.ReadWrite",
        "Calendars.Read.Shared",
        "Chat.ReadWrite",
        "ChatMessage.Send",
        "Team.ReadBasic.All",
        "Channel.ReadBasic.All",
        "ChannelMessage.Read.All",
        "OnlineMeetings.Read",
        "OnlineMeetingTranscript.Read.All",
    ]
)
GUID = re.compile(r"^[0-9a-fA-F-]{36}$")
LINE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)=(.*)$")

# (key, prompt, secret, validator)
QUESTIONS: list[tuple[str, str, bool, str | None]] = [
    ("ENTRA_TENANT_ID", "Directory (tenant) ID", False, "guid"),
    ("ENTRA_CLIENT_ID", "Application (client) ID", False, "guid"),
    ("ENTRA_CLIENT_SECRET", "Client secret VALUE (hidden)", True, None),
    ("ALLOWED_USER_EMAILS", "Test CEO email(s) allowed to sign in, comma-separated", False, "email"),
    ("PUBLIC_BASE_URL", "App URL (no Docker: http://localhost:3000, Docker: http://localhost:8080)", False, "url"),
    ("ANTHROPIC_API_KEY", "Anthropic API key (hidden; blank = chat/briefs disabled)", True, None),
    ("VOYAGE_API_KEY", "Voyage AI key (hidden; blank = keyword search only)", True, None),
]


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        m = LINE.match(line)
        if m:
            raw = m.group(2).strip()
            if raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
                raw = raw[1:-1].replace("'\\''", "'")
            elif "#" in raw and not raw.startswith(("'", '"')):
                raw = raw.split(" #", 1)[0].strip()
            values[m.group(1)] = raw
    return values


def quote(value: str) -> str:
    """Single-quoted: read literally by both `set -a; . .env` (Makefile) and python-dotenv.
    Neither format has a shared escape for a single quote, so such values are rejected."""
    if value == "":
        return ""
    if "'" in value or "\n" in value:
        raise ValueError("values cannot contain single quotes or newlines")
    return "'" + value + "'"


def valid(kind: str | None, value: str) -> bool:
    if "'" in value or "\n" in value:
        return False
    if not value or kind is None:
        return True
    if kind == "guid":
        return bool(GUID.match(value))
    if kind == "email":
        return all("@" in e for e in value.split(","))
    if kind == "url":
        return value.startswith(("http://", "https://")) and not value.endswith("/")
    return True


def ask(key: str, prompt: str, secret: bool, kind: str | None, current: str) -> str:
    while True:
        if secret:
            shown = " [keep existing]" if current else ""
            value = getpass.getpass(f"{prompt}{shown}: ").strip() or current
        else:
            value = input(f"{prompt} [{current}]: ").strip() or current
        if valid(kind, value):
            return value
        print(f"  That doesn't look right for {key}; try again.")


def render(values: dict[str, str]) -> str:
    out: list[str] = []
    seen: set[str] = set()
    for line in EXAMPLE.read_text().splitlines():
        m = LINE.match(line)
        if m and m.group(1) in values:
            key = m.group(1)
            out.append(f"{key}={quote(values[key])}")
            seen.add(key)
        else:
            out.append(line)
    extra = [k for k in values if k not in seen]
    if extra:
        out.append("")
        out.append("# Added by scripts/configure_env.py")
        out.extend(f"{k}={quote(values[k])}" for k in extra)
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--non-interactive", action="store_true")
    args = parser.parse_args()

    # Defaults come from an existing .env only; .env.example is just the layout/template.
    current = parse_env(ENV)
    current.setdefault("PUBLIC_BASE_URL", "http://localhost:3000")
    presets = {k[len("COS_PRESET_") :]: v for k, v in os.environ.items() if k.startswith("COS_PRESET_")}
    for item in args.set:
        key, sep, value = item.partition("=")
        if not sep:
            parser.error(f"--set expects KEY=VALUE, got {item!r}")
        presets[key] = value

    values = dict(current)
    values.update(presets)
    if not args.non_interactive:
        print("Configuring .env for a Microsoft 365 TEST tenant. Press Enter to keep a value.\n")
        for key, prompt, secret, kind in QUESTIONS:
            if key in presets:
                continue
            values[key] = ask(key, prompt, secret, kind, current.get(key, ""))

    base = values.get("PUBLIC_BASE_URL") or "http://localhost:3000"
    sync_auth = values.get("GRAPH_SYNC_AUTH") or "delegated"
    delegated = sync_auth == "delegated"
    values.update(
        {
            "APP_ENV": "local",
            "PUBLIC_BASE_URL": base,
            "SESSION_COOKIE_SECURE": "true" if base.startswith("https://") else "false",
            "GRAPH_SYNC_AUTH": sync_auth,
            "GRAPH_DELEGATED_SCOPES": presets.get("GRAPH_DELEGATED_SCOPES", TEST_SCOPES),
            # Call records need application permissions; off in the delegated test profile.
            "CALL_RECORDS_ENABLED": "false" if delegated else "true",
            "EMBEDDING_PROVIDER": "voyage" if values.get("VOYAGE_API_KEY") else "none",
            "REDIS_URL": presets.get("REDIS_URL", current.get("REDIS_URL") or "redis://localhost:6379/0"),
            "CELERY_BROKER_URL": presets.get(
                "CELERY_BROKER_URL", current.get("CELERY_BROKER_URL") or "redis://localhost:6379/1"
            ),
        }
    )
    if not values.get("TOKEN_ENCRYPTION_KEY"):
        values["TOKEN_ENCRYPTION_KEY"] = base64.b64encode(os.urandom(32)).decode()

    required = ("ENTRA_TENANT_ID", "ENTRA_CLIENT_ID", "ENTRA_CLIENT_SECRET", "ALLOWED_USER_EMAILS")
    missing = [k for k in required if not values.get(k)]

    for key, value in values.items():
        if not valid(None, value):
            print(f"{key} contains a single quote or newline, which .env cannot hold safely.")
            return 2
    if ENV.exists():
        backup = ENV.with_name(f".env.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(ENV, backup)
        os.chmod(backup, 0o600)
        print(f"Backed up existing .env to {backup.name}")
    ENV.write_text(render(values))
    os.chmod(ENV, 0o600)

    print(f"\nWrote {ENV} (mode 600). Redirect URI to register in Entra:")
    print(f"  {base}/api/v1/auth/callback")
    if missing:
        print("Still missing: " + ", ".join(missing))
        return 1
    if not values.get("ANTHROPIC_API_KEY"):
        print("Note: no ANTHROPIC_API_KEY, so chat, extraction, prep, digests and briefs are off.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
