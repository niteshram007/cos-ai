"""Is the person on a Teams call right now? Read from their Microsoft Teams presence.

The browser can't see calls on the computer, so the open Chief of Staff tab asks this every
~20 s and starts recording when the answer turns to in-call. Uses the app's own token with the
application permission Presence.Read.All (granted once by the tenant admin in Entra); answers
are cached briefly per person so polling tabs don't reach Graph more than every 10 s.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis

from app.auth.token_store import acquire_app_token
from app.connectors.microsoft.graph_client import GraphClient, GraphError
from app.core.config import get_settings
from app.db.models import Principal

log = logging.getLogger(__name__)

# Graph presence activities that mean a live call (not a calendar "in a meeting").
CALL_ACTIVITIES = frozenset({"InACall", "InAConferenceCall", "Presenting"})
FRESH_SECONDS = 10
# Not set up (permission missing, no Microsoft account): don't ask Graph again for a while.
UNAVAILABLE_SECONDS = 300
_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")

PresenceFetcher = Callable[[str], Awaitable[dict[str, Any]]]


async def _graph_presence(object_id: str) -> dict[str, Any]:
    settings = get_settings()
    async with GraphClient(
        acquire_app_token, base_url=settings.graph_base_url, max_retries=1
    ) as graph:
        data: dict[str, Any] = await graph.get_json(f"/users/{object_id}/presence")
        return data


async def call_status(
    redis: Redis, principal: Principal, fetch: PresenceFetcher = _graph_presence
) -> dict[str, Any]:
    key = f"presence:{principal.id}"
    cached = await redis.get(key)
    if cached:
        result: dict[str, Any] = json.loads(cached)
        return result
    if not _GUID.match(principal.aad_object_id or ""):
        result, ttl = {"available": False, "reason": "no_microsoft_account"}, UNAVAILABLE_SECONDS
    else:
        try:
            p = await fetch(principal.aad_object_id)
            activity = str(p.get("activity") or "")
            result = {
                "available": True,
                "in_call": activity in CALL_ACTIVITIES,
                "activity": activity or None,
            }
            ttl = FRESH_SECONDS
        except GraphError as exc:
            reason = "permission_missing" if exc.status in (401, 403) else "unavailable"
            log.info("teams presence unavailable", extra={"status": exc.status})
            result = {"available": False, "reason": reason}
            ttl = UNAVAILABLE_SECONDS if reason == "permission_missing" else 60
        except Exception:  # token or network: try again in a minute
            log.warning("teams presence failed", exc_info=True)
            result, ttl = {"available": False, "reason": "unavailable"}, 60
    await redis.set(key, json.dumps(result), ex=ttl)
    return result
