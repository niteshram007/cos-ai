"""Which Microsoft Graph permissions are granted, read from the tokens themselves (2026-12-21).

Once an administrator grants a permission (with admin consent) in Microsoft Entra, Microsoft puts
it in every token the app gets: delegated ones in the user token's `scp` claim, application
ones in the app token's `roles` claim. The app does not have to ask for them, so they are
deliberately NOT added to GRAPH_DELEGATED_SCOPES: asking for a permission that has not been
granted yet would make every user's token refresh fail. Features check the grant (or just call
Graph and handle 403), so each one switches on by itself when the permission is granted.

Only the claims are read, never logged or returned; the tokens are not verified here because
they come straight from Microsoft's token endpoint through MSAL.
"""

from __future__ import annotations

import base64
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy import select

from app.auth.token_store import (
    TokenCacheStore,
    acquire_app_token,
    acquire_delegated_token,
    get_cipher,
)
from app.db.models import OAuthTokenCache
from app.db.session import get_sessionmaker

log = logging.getLogger(__name__)

CACHE_KEY = "graphperms"
CACHE_SECONDS = 15 * 60
# Enough users to see permissions some people consented to themselves; tenant-wide consent
# shows up in everyone's token.
SAMPLE_USERS = 20


@dataclass(frozen=True)
class Planned:
    permission: str
    kind: Literal["delegated", "application"]
    enables: str
    # True when the app already uses it once granted; False: granted ahead of a future feature.
    in_use: bool


# docs/graph-permissions.md section 7, plus the ones the app uses today.
CATALOG: tuple[Planned, ...] = (
    Planned("Mail.ReadWrite", "delegated", "Read mail, draft replies", True),
    Planned("Mail.Send", "delegated", "Send approved emails", True),
    Planned("Calendars.ReadWrite", "delegated", "Calendar, schedule meetings", True),
    Planned("Calendars.Read.Shared", "delegated", "Colleagues' free/busy", True),
    Planned("Chat.ReadWrite", "delegated", "Teams chats", True),
    Planned("ChatMessage.Send", "delegated", "Send approved Teams messages", True),
    Planned("OnlineMeetings.Read", "delegated", "Teams meeting details", True),
    Planned("People.Read", "delegated", "Who you work with", True),
    Planned("User.ReadBasic.All", "delegated", "Look up colleagues", True),
    Planned(
        "Presence.Read.All",
        "delegated",
        "Colleagues' Teams availability in chat; your own call status for recording",
        True,
    ),
    Planned(
        "Presence.Read.All",
        "application",
        "Teams call detection for browser recording (all users)",
        True,
    ),
    Planned("Tasks.ReadWrite", "delegated", "Microsoft To Do and Planner tasks", False),
    Planned("MailboxSettings.ReadWrite", "delegated", "Working hours, out-of-office", False),
    Planned("Contacts.ReadWrite", "delegated", "Outlook contacts", False),
    Planned("Chat.Create", "delegated", "Start new Teams chats", False),
    Planned("ChannelMessage.Send", "delegated", "Post to Teams channels", False),
    Planned("OnlineMeetings.ReadWrite", "delegated", "Create Teams meeting links", False),
    Planned("OnlineMeetingTranscript.Read.All", "delegated", "Teams meeting transcripts", False),
    Planned("Files.Read.All", "delegated", "OneDrive and SharePoint files", False),
    Planned("Sites.Read.All", "delegated", "Search SharePoint sites", False),
)


def claims(token: str) -> dict[str, Any]:
    """The JWT payload (no signature check; see the module docstring)."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(part))
        return data if isinstance(data, dict) else {}
    except (IndexError, ValueError):
        return {}


def scopes_of(token: str) -> set[str]:
    return set(str(claims(token).get("scp") or "").split())


def roles_of(token: str) -> set[str]:
    roles = claims(token).get("roles") or []
    return {str(r) for r in roles} if isinstance(roles, list) else set()


async def granted(redis: Redis | None = None) -> dict[str, list[str]]:
    """{"delegated": [...], "application": [...]}: what Microsoft currently grants the app.
    Delegated is the union over up to SAMPLE_USERS signed-in users. Cached for 15 minutes."""
    if redis is not None:
        cached = await redis.get(CACHE_KEY)
        if cached:
            result: dict[str, list[str]] = json.loads(cached)
            return result
    delegated: set[str] = set()
    application: set[str] = set()
    try:
        application = roles_of(await acquire_app_token())
    except Exception:  # noqa: BLE001 - no app credential or Entra unreachable: shown as none
        log.info("app token unavailable for the permission check")
    # Its own session: a token refresh may rotate the refresh token, which must be saved.
    async with get_sessionmaker()() as db:
        ids: list[uuid.UUID] = list(
            (await db.scalars(select(OAuthTokenCache.principal_id).limit(SAMPLE_USERS))).all()
        )
        store = TokenCacheStore(db, get_cipher())
        for pid in ids:
            try:
                delegated |= scopes_of(await acquire_delegated_token(store, pid))
            except Exception:  # noqa: BLE001 - that user must sign in again; skip them
                log.info("permission check skipped a user without a usable token")
        await db.commit()
    delegated -= {"openid", "profile", "email", "offline_access"}
    result = {"delegated": sorted(delegated), "application": sorted(application)}
    if redis is not None:
        await redis.set(CACHE_KEY, json.dumps(result), ex=CACHE_SECONDS)
    return result


def catalog_report(grants: dict[str, list[str]]) -> list[dict[str, Any]]:
    have = {"delegated": set(grants["delegated"]), "application": set(grants["application"])}
    return [
        {
            "permission": p.permission,
            "kind": p.kind,
            "enables": p.enables,
            "in_use": p.in_use,
            "granted": p.permission in have[p.kind],
        }
        for p in CATALOG
    ]
