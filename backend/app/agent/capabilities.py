"""What the agent can use for a principal. People who sign in with a password or link, and never
with Microsoft, get the agent without Microsoft 365 tools (and a prompt that says so)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools.registry import Tool
from app.core.config import get_settings
from app.db.models import OAuthTokenCache

# Tools that read or act on Outlook, the calendar, Teams or the directory through Graph data.
MICROSOFT_TOOLS = frozenset(
    {
        "draft_email",
        "find_meeting_times",
        "find_person",
        "get_calendar",
        "get_meeting",
        "get_thread",
        "post_teams_message",
        "recent_emails",
        "respond_to_invite",
        "schedule_meeting",
        "send_email",
    }
)


async def microsoft_connected(db: AsyncSession, principal_id: uuid.UUID) -> bool:
    if not get_settings().entra_configured:
        return False
    row = await db.scalar(
        select(OAuthTokenCache.principal_id).where(OAuthTokenCache.principal_id == principal_id)
    )
    return row is not None


def tools_for(tools: Sequence[Tool], connected: bool) -> list[Tool]:
    return list(tools) if connected else [t for t in tools if t.name not in MICROSOFT_TOOLS]
