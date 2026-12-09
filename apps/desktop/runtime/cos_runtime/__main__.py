"""Sidecar entry point.

Environment (set by the Tauri shell):
  COS_RUNTIME_SECRET  bearer secret for the local API (required)
  COS_RUNTIME_PORT    port on 127.0.0.1 (0 = pick a free port; default 0)
  COS_DATA_DIR        data directory (default: platform user-data dir "ChiefOfStaff")
  COS_EXIT_ON_STDIN_EOF=1  exit when stdin closes (parent process died)

Prints exactly one line `COS_RUNTIME_READY port=<port>` on stdout once listening.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import sys

import uvicorn

from cos_runtime.api import create_app
from cos_runtime.config import data_dir
from cos_runtime.runtime import Runtime

PURGE_INTERVAL_SECONDS = 6 * 3600


async def _watch_stdin(server: uvicorn.Server) -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, sys.stdin.read)
    server.should_exit = True


async def _purge(runtime: Runtime) -> None:
    while True:
        runtime.activity.purge()
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)


async def serve() -> int:
    secret = os.environ.get("COS_RUNTIME_SECRET", "")
    if len(secret) < 16:
        print("COS_RUNTIME_SECRET (16+ chars) is required", file=sys.stderr)
        return 2
    logging.basicConfig(level=os.environ.get("COS_LOG_LEVEL", "INFO"), stream=sys.stderr)
    runtime = Runtime(data_dir())
    app = create_app(runtime, secret)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", int(os.environ.get("COS_RUNTIME_PORT", "0"))))
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")
    server = uvicorn.Server(config)

    serving = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started and not serving.done():  # noqa: ASYNC110 - uvicorn has no event
        await asyncio.sleep(0.05)
    if serving.done():
        return 1
    print(f"COS_RUNTIME_READY port={port}", flush=True)

    background = [asyncio.create_task(_purge(runtime))]
    if os.environ.get("COS_EXIT_ON_STDIN_EOF") == "1":
        background.append(asyncio.create_task(_watch_stdin(server)))
    runtime.client.start()
    runtime.recorder.resume_pending()
    runtime.autorecord.start()
    try:
        await serving
    finally:
        for task in background:
            task.cancel()
        with contextlib.suppress(Exception):
            await runtime.aclose()
    return 0


def main() -> None:
    sys.exit(asyncio.run(serve()))


if __name__ == "__main__":
    main()
