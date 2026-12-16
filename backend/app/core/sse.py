"""Server-Sent Events helpers."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

# An SSE comment line: clients ignore it, but it keeps the response from looking idle.
KEEPALIVE = b": keepalive\n\n"
# Proxies in front of the app cut a response that sends nothing for a while: the Microsoft
# Entra application proxy after 85 s ("Default" backend timeout), nginx after its read timeout.
KEEPALIVE_SECONDS = 15.0


async def with_keepalive(
    events: AsyncIterator[bytes], every: float = KEEPALIVE_SECONDS
) -> AsyncIterator[bytes]:
    """Relay `events`, sending a keepalive comment whenever nothing has been sent for `every`
    seconds (a long tool call, a slow model start). If the client goes away, the source is
    cancelled and closed so its cleanup (`finally` blocks) still runs."""
    source = aiter(events)
    pending: asyncio.Future[bytes] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(anext(source))
            done, _ = await asyncio.wait({pending}, timeout=every)
            if not done:
                yield KEEPALIVE
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                return
            finally:
                pending = None
            yield chunk
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
        aclose = getattr(source, "aclose", None)
        if aclose is not None:
            await aclose()
