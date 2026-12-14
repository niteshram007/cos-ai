from __future__ import annotations

import math
import time
from functools import lru_cache
from typing import Any

from redis.asyncio import Redis

from app.core.config import get_settings


@lru_cache
def get_redis() -> Redis:
    return Redis.from_url(get_settings().redis_url, decode_responses=True)


# redis-py 8 connections time out socket reads after 5 s by default (socket_timeout=5), so one
# BLPOP that blocks longer raises TimeoutError instead of returning None. Wait in short blocking
# steps until the deadline instead.
BLOCK_STEP_SECONDS = 3


async def blpop_wait(redis: Redis, key: str, seconds: float) -> Any:
    """BLPOP `key` for up to `seconds`, in steps short enough for the client's socket timeout.
    Returns (key, value) or None at the deadline."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        got = await redis.blpop([key], timeout=max(1, min(BLOCK_STEP_SECONDS, math.ceil(left))))
        if got is not None:
            return got
    return None
