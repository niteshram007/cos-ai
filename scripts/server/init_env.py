#!/usr/bin/env python3
"""Create or update the server's production settings file (run ON the server).

    python3 app/scripts/server/init_env.py [--file ~/cos/shared/.env.prod]

- Database/Redis passwords and the token-encryption key are generated once and kept on re-runs.
- Secrets (client secret, API keys) are typed with hidden input and are never printed.
- The file is written with mode 600. Re-running keeps every existing value as the default.

Values are single-quoted so Docker Compose reads them literally (no `$` interpolation).
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import secrets
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from configure_env import TEST_SCOPES, ask, parse_env, quote  # noqa: E402

GENERATED = {
    "POSTGRES_PASSWORD": lambda: secrets.token_hex(24),
    "REDIS_PASSWORD": lambda: secrets.token_hex(24),
    "TOKEN_ENCRYPTION_KEY": lambda: base64.b64encode(secrets.token_bytes(32)).decode(),
}

# (key, prompt, secret, validator)
QUESTIONS: list[tuple[str, str, bool, str | None]] = [
    ("PUBLIC_BASE_URL", "Public URL people open (https://<server IP or DNS name>, no trailing slash)", False, "url"),
    ("ADMIN_EMAILS", "Administrator Microsoft account email(s), comma-separated", False, "email"),
    ("ENTRA_TENANT_ID", "Entra Directory (tenant) ID", False, "guid"),
    ("ENTRA_CLIENT_ID", "Entra Application (client) ID", False, "guid"),
    ("ENTRA_CLIENT_SECRET", "Entra client secret VALUE (hidden; blank if using a certificate)", True, None),
    ("ANTHROPIC_API_KEY", "Anthropic API key (hidden; blank = chat/briefs disabled)", True, None),
    ("VOYAGE_API_KEY", "Voyage AI key (hidden; blank = keyword search only)", True, None),
]

ORDER = [
    "APP_ENV", "PUBLIC_BASE_URL", "LOG_LEVEL", "ADMIN_EMAILS",
    "POSTGRES_PASSWORD", "REDIS_PASSWORD", "DATABASE_URL", "REDIS_URL", "CELERY_BROKER_URL",
    "ENTRA_TENANT_ID", "ENTRA_CLIENT_ID", "ENTRA_CLIENT_SECRET", "ENTRA_ALLOW_CLIENT_SECRET",
    "LINK_LOGIN_ENABLED", "PASSWORD_LOGIN_ENABLED",
    "GRAPH_DELEGATED_SCOPES", "GRAPH_WEBHOOKS_ENABLED", "DELTA_SYNC_INTERVAL_SECONDS",
    "TOKEN_ENCRYPTION_KEY", "TOKEN_ENCRYPTION_KEY_VERSION", "SESSION_COOKIE_SECURE",
    "ANTHROPIC_API_KEY", "VOYAGE_API_KEY", "EMBEDDING_PROVIDER",
]


def guess_url() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outward interface
            return f"https://{s.getsockname()[0]}"
    except OSError:
        return "https://localhost"


def is_private(url: str) -> bool:
    host = re.sub(r"^https?://", "", url).split("/")[0].split(":")[0]
    return bool(
        re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.)", host)
        or host.endswith((".local", ".lan", ".internal", ".corp"))
        or host == "localhost"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file", type=Path, default=Path.home() / "cos" / "shared" / ".env.prod")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="non-secret overrides")
    p.add_argument("--non-interactive", action="store_true")
    args = p.parse_args()

    path: Path = args.file.expanduser()
    current = parse_env(path)
    values = dict(current)
    for key, make in GENERATED.items():
        values.setdefault(key, make())
    values.setdefault("PUBLIC_BASE_URL", guess_url())
    for item in args.set:
        k, _, v = item.partition("=")
        values[k.strip()] = v.strip()

    if not args.non_interactive:
        print(f"Configuring {path}. Press Enter to keep the value in brackets.\n")
        for key, prompt, secret, kind in QUESTIONS:
            values[key] = ask(key, prompt, secret, kind, values.get(key, ""))

    required = ["PUBLIC_BASE_URL", "ADMIN_EMAILS"]
    if "true" not in (values.get("LINK_LOGIN_ENABLED", "").lower(), values.get("PASSWORD_LOGIN_ENABLED", "").lower()):
        required += ["ENTRA_TENANT_ID", "ENTRA_CLIENT_ID"]  # links let the app run without Entra
    missing = [k for k in required if not values.get(k)]
    if missing:
        print(f"Missing: {', '.join(missing)}. Run again without --non-interactive.", file=sys.stderr)
        return 1

    pg, rd = values["POSTGRES_PASSWORD"], values["REDIS_PASSWORD"]
    values.update(
        {
            "APP_ENV": values.get("APP_ENV") or "production",
            "LOG_LEVEL": values.get("LOG_LEVEL") or "INFO",
            "DATABASE_URL": f"postgresql+asyncpg://cos:{pg}@postgres:5432/cos",
            "REDIS_URL": f"redis://:{rd}@redis:6379/0",
            "CELERY_BROKER_URL": f"redis://:{rd}@redis:6379/1",
            "SESSION_COOKIE_SECURE": "true",
            "TOKEN_ENCRYPTION_KEY_VERSION": values.get("TOKEN_ENCRYPTION_KEY_VERSION") or "v1",
            "GRAPH_DELEGATED_SCOPES": values.get("GRAPH_DELEGATED_SCOPES") or TEST_SCOPES,
            "EMBEDDING_PROVIDER": values.get("EMBEDDING_PROVIDER") or ("voyage" if values.get("VOYAGE_API_KEY") else "none"),
        }
    )
    if values.get("ENTRA_CLIENT_SECRET") and not values.get("ENTRA_CLIENT_CERT_PATH"):
        values["ENTRA_ALLOW_CLIENT_SECRET"] = "true"
    if "GRAPH_WEBHOOKS_ENABLED" not in current:
        # Microsoft can only deliver change notifications to a public HTTPS address.
        values["GRAPH_WEBHOOKS_ENABLED"] = "false" if is_private(values["PUBLIC_BASE_URL"]) else "true"
    if values["GRAPH_WEBHOOKS_ENABLED"] == "false":
        values.setdefault("DELTA_SYNC_INTERVAL_SECONDS", "300")

    try:
        body = "# Chief of Staff server settings. Generated by scripts/server/init_env.py; keep private (mode 600).\n"
        keys = ORDER + sorted(k for k in values if k not in ORDER)
        body += "".join(f"{k}={quote(values[k])}\n" for k in keys if values.get(k, "") != "")
    except ValueError as exc:
        print(f"Cannot write the file: {exc}", file=sys.stderr)
        return 1

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        backup.write_bytes(path.read_bytes())
        os.chmod(backup, 0o600)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(body)
    os.chmod(path, 0o600)
    print(f"\nWrote {path} (mode 600). Secrets were not printed.")
    print(f"Sign-in redirect URI to register in Entra: {values['PUBLIC_BASE_URL']}/api/v1/auth/callback")
    if values["GRAPH_WEBHOOKS_ENABLED"] == "false":
        print(
            "Graph webhooks are off (private address): data refreshes by polling every "
            f"{int(values['DELTA_SYNC_INTERVAL_SECONDS']) // 60} minutes."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
