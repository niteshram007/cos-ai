"""MSAL confidential-client construction.

MSAL Python is synchronous (it uses `requests`), so every call that may hit the network is run in a
worker thread via `anyio.to_thread.run_sync` by the callers in this package.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import msal

from app.core.config import Settings, get_settings

GRAPH_DEFAULT_SCOPE = "https://graph.microsoft.com/.default"


def _client_credential(settings: Settings) -> Any:
    if settings.entra_client_cert_path:
        if not settings.entra_client_cert_thumbprint:
            raise RuntimeError("ENTRA_CLIENT_CERT_THUMBPRINT is required with a certificate")
        return {
            "private_key": Path(settings.entra_client_cert_path).read_text(),
            "thumbprint": settings.entra_client_cert_thumbprint,
        }
    if settings.entra_client_secret:
        return settings.entra_client_secret
    raise RuntimeError("Configure ENTRA_CLIENT_CERT_PATH (preferred) or ENTRA_CLIENT_SECRET")


def build_msal_app(
    settings: Settings | None = None, cache: msal.TokenCache | None = None
) -> msal.ConfidentialClientApplication:
    settings = settings or get_settings()
    return msal.ConfidentialClientApplication(
        client_id=settings.entra_client_id,
        client_credential=_client_credential(settings),
        authority=settings.authority,
        token_cache=cache,
    )


@lru_cache
def app_only_msal() -> msal.ConfidentialClientApplication:
    """Process-wide app for client-credentials tokens; MSAL caches the app token in memory."""
    return build_msal_app()
