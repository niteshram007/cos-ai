"""Which AI model a person's chat uses.

Each access entry (AccessGrant) has an `ai_provider`:
- "org": the organisation's Claude account (ANTHROPIC_API_KEY on the server), the default;
- "anthropic": Claude with the person's own API key;
- "endpoint": one of the organisation's OpenAI-compatible endpoints (AIEndpoint, e.g. a locally
  hosted model), with the person's own key if they have one, otherwise the endpoint's key.

Admins set it on the Admin page (also before the person first signs in); people can change it in
Settings → AI model. Keys are envelope-encrypted (app.core.crypto) and never returned by the API;
only the last four characters are shown.

Background work (meeting notes, briefs, the Mind) still uses the organisation's Claude account.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import anthropic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.access import normalise
from app.core.config import Settings
from app.db.models import AccessGrant, AIEndpoint, Principal

PROVIDERS = ("org", "anthropic", "endpoint")
_clients: dict[str, Any] = {}


def _cipher():  # noqa: ANN202
    from app.auth.token_store import get_cipher

    return get_cipher()


def seal_key(key: str, context: str) -> bytes:
    from app.core.crypto import pack_blob

    return pack_blob(_cipher().encrypt(key.encode(), context=context))


def open_key(blob: bytes | None, context: str) -> str | None:
    if not blob:
        return None
    from app.core.crypto import unpack_blob

    return _cipher().decrypt(unpack_blob(blob), context=context).decode()


def grant_context(grant_id: uuid.UUID) -> str:
    return f"ai-key:{grant_id}"


def endpoint_context(endpoint_id: uuid.UUID) -> str:
    return f"ai-endpoint-key:{endpoint_id}"


def hint(key: str) -> str:
    return key[-4:] if len(key) >= 8 else "…"


def clean_base_url(url: str) -> str:
    """http(s) URL without credentials, query or fragment; trailing slash and a pasted
    /chat/completions removed. Raises ValueError."""
    raw = url.strip()
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("the endpoint must be an http:// or https:// URL")
    if parts.username or parts.password:
        raise ValueError("put the key in the API key field, not in the URL")
    if parts.query or parts.fragment:
        raise ValueError("the endpoint URL must not have a query string")
    base = raw.rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return base.rstrip("/")


@dataclass
class ChatProvider:
    kind: str  # org | anthropic | endpoint
    client: Any | None  # None: not usable (no key configured)
    label: str  # shown in chat ("Answered by ...") for an endpoint
    tools: bool = True
    endpoint_id: uuid.UUID | None = None

    @property
    def is_endpoint(self) -> bool:
        return self.kind == "endpoint"


def _cached(key: str, make: Any) -> Any:
    # One client per distinct configuration; keyed by a hash so keys aren't kept as dict keys.
    digest = hashlib.sha256(key.encode()).hexdigest()
    if digest not in _clients:
        if len(_clients) > 256:
            _clients.clear()
        _clients[digest] = make()
    return _clients[digest]


def anthropic_client(api_key: str, workspace_id: str | None = None) -> anthropic.AsyncAnthropic:
    headers = {"anthropic-workspace-id": workspace_id} if workspace_id else {}
    return _cached(
        f"anthropic\0{api_key}\0{workspace_id}",
        lambda: anthropic.AsyncAnthropic(api_key=api_key, max_retries=3, default_headers=headers),
    )


def endpoint_client(endpoint: AIEndpoint, api_key: str | None) -> Any:
    from app.agent.openai_compat import OpenAICompatClient

    return _cached(
        f"endpoint\0{endpoint.base_url}\0{endpoint.model}\0{api_key}\0{endpoint.tools}",
        lambda: OpenAICompatClient(
            endpoint.base_url, endpoint.model, api_key, tools=endpoint.tools
        ),
    )


async def grant_of(db: AsyncSession, principal: Principal) -> AccessGrant | None:
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.principal_id == principal.id))
    if grant is None:
        grant = await db.scalar(
            select(AccessGrant).where(AccessGrant.email == normalise(principal.email))
        )
    return grant


async def provider_for(db: AsyncSession, principal: Principal, settings: Settings) -> ChatProvider:
    grant = await grant_of(db, principal)
    kind = grant.ai_provider if grant is not None and grant.ai_provider in PROVIDERS else "org"
    if grant is not None and kind == "anthropic":
        key = open_key(grant.ai_api_key, grant_context(grant.id))
        if key:
            return ChatProvider("anthropic", anthropic_client(key), "Claude (your key)")
        kind = "org"
    if grant is not None and kind == "endpoint" and grant.ai_endpoint_id is not None:
        endpoint = await db.get(AIEndpoint, grant.ai_endpoint_id)
        if endpoint is not None:
            key = open_key(grant.ai_api_key, grant_context(grant.id)) or open_key(
                endpoint.api_key, endpoint_context(endpoint.id)
            )
            return ChatProvider(
                "endpoint",
                endpoint_client(endpoint, key),
                endpoint.name,
                tools=endpoint.tools,
                endpoint_id=endpoint.id,
            )
        kind = "org"
    client = (
        anthropic_client(settings.anthropic_api_key, settings.anthropic_workspace_id)
        if settings.anthropic_api_key
        else None
    )
    return ChatProvider("org", client, "Claude")


async def check(provider: ChatProvider, settings: Settings) -> tuple[bool, str]:
    """Send a tiny request; (ok, message for the person)."""
    from app.agent.runtime import api_error_message

    if provider.client is None:
        return False, "No AI key is configured for this choice."
    model = settings.light_model if provider.kind != "endpoint" else "endpoint"
    try:
        message = await provider.client.beta.messages.create(
            model=model,
            max_tokens=16,
            messages=[{"role": "user", "content": "Reply with the word OK."}],
        )
    except anthropic.APIStatusError as exc:
        return False, api_error_message(exc)
    except anthropic.APIConnectionError:
        return False, "Could not reach the AI service. Check the endpoint address."
    reply = "".join(getattr(b, "text", "") for b in message.content).strip()
    return (
        True,
        f"Connected ({getattr(message, 'model', '') or provider.label}): {reply[:40] or 'no text'}",
    )
