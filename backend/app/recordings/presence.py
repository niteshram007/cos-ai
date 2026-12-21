"""Is the person on a Teams call right now? Read from their Microsoft Teams presence.

The browser can't see calls on the computer, so the open Chief of Staff tab asks this every
~20 s and starts recording when the answer turns to in-call. Uses the app's own token with the
application permission Presence.Read.All (granted once by the tenant admin in Entra); answers
are cached briefly per person so polling tabs don't reach Graph more than every 10 s.

Since 2026-12-21 the delegated grant works too: without the application permission, the
person's own token reads their own presence (/me/presence, Presence.Read or Presence.Read.All).
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.token_store import ReauthRequired, acquire_app_token
from app.connectors.microsoft.factory import delegated_graph_client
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


# The application permission was refused: don't ask with the app token again until then.
_app_denied_until = 0.0


async def _graph_presence(
    object_id: str, db: AsyncSession | None = None, principal_id: uuid.UUID | None = None
) -> dict[str, Any]:
    global _app_denied_until
    settings = get_settings()
    if time.monotonic() >= _app_denied_until or db is None or principal_id is None:
        try:
            async with GraphClient(
                acquire_app_token, base_url=settings.graph_base_url, max_retries=1
            ) as graph:
                data: dict[str, Any] = await graph.get_json(f"/users/{object_id}/presence")
                return data
        except GraphError as exc:
            if exc.status not in (401, 403) or db is None or principal_id is None:
                raise
            _app_denied_until = time.monotonic() + UNAVAILABLE_SECONDS
    # The person's own presence with their own (delegated) token.
    try:
        async with delegated_graph_client(db, principal_id) as graph:
            mine: dict[str, Any] = await graph.get_json("/me/presence")
    except ReauthRequired:
        # No Microsoft sign-in to fall back on: the application permission is what's missing.
        raise GraphError(403, "Forbidden", "Presence.Read.All not granted") from None
    await db.commit()  # keeps a rotated refresh token
    return mine


async def call_status(
    redis: Redis,
    principal: Principal,
    fetch: PresenceFetcher | None = None,
    db: AsyncSession | None = None,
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
            p = await (
                fetch(principal.aad_object_id)
                if fetch is not None
                else _graph_presence(principal.aad_object_id, db, principal.id)
            )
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
