#!/usr/bin/env python3
"""Set one secret in the server settings with hidden input (never echoed, never in shell history).

    python3 ~/cos/app/scripts/server/set_secret.py ENTRA_CLIENT_SECRET

Then apply it: bash ~/cos/app/scripts/server/remote.sh up
"""

import getpass
import os
import re
import sys

ALLOWED = {"ENTRA_CLIENT_SECRET", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ALLOWED:
        print(f"usage: {sys.argv[0]} {'|'.join(sorted(ALLOWED))}", file=sys.stderr)
        return 2
    key = sys.argv[1]
    value = getpass.getpass(f"{key} (hidden): ").strip()
    if not value or "'" in value or "\n" in value:
        print("Nothing saved: empty value or it contains a quote/newline.", file=sys.stderr)
        return 1
    path = os.path.expanduser(os.environ.get("COS_ENV_FILE", "~/cos/shared/.env.prod"))
    lines = [l for l in open(path).read().splitlines() if not re.match(rf"\s*{key}\s*=", l)]
    lines.append(f"{key}='{value}'")
    if key == "ENTRA_CLIENT_SECRET":
        lines = [l for l in lines if not re.match(r"\s*ENTRA_ALLOW_CLIENT_SECRET\s*=", l)]
        lines.append("ENTRA_ALLOW_CLIENT_SECRET='true'")
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, ("\n".join(lines) + "\n").encode())
    os.close(fd)
    os.replace(path + ".tmp", path)
    print(f"Saved {key} ({len(value)} characters) to {path}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
