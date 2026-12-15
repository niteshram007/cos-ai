"""Spike: N concurrent streamed answers through the gateway while timing the live app's /healthz.

Run on the server next to a gateway started with SPIKE_FAKE=1 (canned ~2 s answers, no
Anthropic calls), so this measures the gateway and the box, not the model:

    docker run --rm -i --network host -e SPIKE_TOKEN=... <backend image> python - \
        http://127.0.0.1:18090 https://127.0.0.1/healthz 10 50 100 < loadtest.py
"""

from __future__ import annotations

import asyncio
import os
import statistics
import sys
import time

import httpx

BODY = {"model": "claude-opus-5-5", "stream": True, "max_tokens": 64,
        "messages": [{"role": "user", "content": "hi"}]}


async def one(client: httpx.AsyncClient, url: str, token: str) -> tuple[float, float, int]:
    started = time.monotonic()
    first = 0.0
    events = 0
    async with client.stream("POST", f"{url}/v1/messages", json=BODY, headers={
        "authorization": f"Bearer {token}", "anthropic-version": "2023-06-01"}) as r:
        r.raise_for_status()
        async for line in r.aiter_lines():
            if line.startswith("event:"):
                if not events:
                    first = time.monotonic() - started
                events += 1
    return first, time.monotonic() - started, events


async def health(client: httpx.AsyncClient, url: str, stop: asyncio.Event, out: list[float]) -> None:
    while not stop.is_set():
        started = time.monotonic()
        try:
            r = await client.get(url, timeout=10)
            out.append(time.monotonic() - started if r.status_code == 200 else float("inf"))
        except httpx.HTTPError:
            out.append(float("inf"))
        await asyncio.sleep(0.25)


def pct(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * p))]


async def level(url: str, health_url: str, token: str, n: int) -> None:
    limits = httpx.Limits(max_connections=n + 5, max_keepalive_connections=n + 5)
    async with httpx.AsyncClient(timeout=60, limits=limits) as client, \
            httpx.AsyncClient(verify=False) as hc:
        stop = asyncio.Event()
        samples: list[float] = []
        h = asyncio.create_task(health(hc, health_url, stop, samples))
        await asyncio.sleep(1.0)  # baseline samples
        started = time.monotonic()
        results = await asyncio.gather(*(one(client, url, token) for _ in range(n)), return_exceptions=True)
        wall = time.monotonic() - started
        stop.set()
        await h
    ok = [r for r in results if not isinstance(r, BaseException) and r[2] >= 44]
    errors = [repr(r)[:80] for r in results if isinstance(r, BaseException)]
    ttfb = [r[0] for r in ok]
    total = [r[1] for r in ok]
    good = [s for s in samples if s != float("inf")]
    print(f"{n:>4} streams: ok {len(ok)}/{n}, wall {wall:.2f} s, first byte p50 {statistics.median(ttfb):.3f} "
          f"p95 {pct(ttfb, .95):.3f} s, total p50 {statistics.median(total):.2f} p95 {pct(total, .95):.2f} s | "
          f"app /healthz p50 {statistics.median(good)*1000:.0f} ms max {max(good)*1000:.0f} ms, "
          f"failed {len(samples) - len(good)}/{len(samples)}" + (f" | errors {errors[:2]}" if errors else ""),
          flush=True)


async def main() -> None:
    url, health_url, *levels = sys.argv[1:]
    for n in map(int, levels):
        await level(url, health_url, os.environ["SPIKE_TOKEN"], n)
        await asyncio.sleep(2)


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    asyncio.run(main())
