"""Embedded PostgreSQL 16 + pgvector for local development without Docker (uses `pgserver`,
already in the backend dev dependencies). Data lives outside the repo, because Postgres socket
paths must not contain spaces.

Run with the backend virtualenv:
    backend/.venv/bin/python scripts/dev_postgres.py start [--write-env]
    backend/.venv/bin/python scripts/dev_postgres.py stop
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

DATA = Path(os.environ.get("COS_DEV_PGDATA", Path.home() / ".local/share/cos-dev/pgdata"))
DB = "cos"
ENV = Path(__file__).resolve().parents[1] / ".env"


def _server(cleanup: str | None):  # noqa: ANN202
    import pgserver

    DATA.parent.mkdir(parents=True, exist_ok=True)
    return pgserver.get_server(DATA, cleanup_mode=cleanup)


async def _prepare(host: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(host=host, user="postgres", database="postgres")
    if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", DB):
        await conn.execute(f'CREATE DATABASE "{DB}"')
    await conn.close()
    conn = await asyncpg.connect(host=host, user="postgres", database=DB)
    await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    await conn.close()


def _write_env(url: str) -> None:
    if not ENV.exists():
        print("No .env yet; run scripts/configure_env.py first, then rerun with --write-env.")
        return
    text = ENV.read_text()
    line = f"DATABASE_URL='{url}'"
    if re.search(r"^DATABASE_URL=.*$", text, flags=re.M):
        text = re.sub(r"^DATABASE_URL=.*$", line, text, count=1, flags=re.M)
    else:
        text += f"\n{line}\n"
    ENV.write_text(text)
    print("Updated DATABASE_URL in .env")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["start", "stop"])
    parser.add_argument("--write-env", action="store_true")
    args = parser.parse_args()
    if args.command == "stop":
        _server("stop").cleanup()
        print("Stopped.")
        return 0
    server = _server(None)  # keep running after this script exits
    host = server.get_uri().split("host=")[1]
    asyncio.run(_prepare(host))
    url = f"postgresql+asyncpg://postgres@/{DB}?host={host}"
    print(f"PostgreSQL running (data: {DATA})")
    print(f"DATABASE_URL={url}")
    if args.write_env:
        _write_env(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
