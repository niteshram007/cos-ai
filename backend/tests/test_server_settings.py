"""Settings used by on-prem pilot servers (docs/runbooks/deploy-to-server.md)."""

import pytest

from app.core.config import Settings
from app.ingestion.service import ensure_subscriptions

PROD = {
    "app_env": "production",
    "entra_tenant_id": "t",
    "entra_client_id": "c",
    "token_encryption_key": "k",
    "admin_emails": ["ceo@contoso.example"],
    "entra_client_secret": "s",
    "session_cookie_secure": True,
}


def test_client_secret_needs_explicit_opt_in_outside_local():
    with pytest.raises(ValueError, match="certificate credential"):
        Settings(_env_file=None, **PROD)
    allowed = Settings(_env_file=None, **PROD, entra_allow_client_secret=True)
    assert allowed.entra_client_secret == "s"


async def test_webhooks_disabled_skips_subscriptions(monkeypatch):
    from app.core import config

    monkeypatch.setattr(config.get_settings(), "graph_webhooks_enabled", False)
    # No db/graph needed: nothing is touched when webhooks are off.
    assert await ensure_subscriptions(None, None, None, None) == {"webhooks": "disabled"}  # type: ignore[arg-type]


def test_workspace_header_only_when_configured():
    from app.api.v1.chat import _anthropic_client

    assert Settings(_env_file=None).anthropic_headers == {}
    s = Settings(_env_file=None, anthropic_workspace_id="wrkspc_123")
    assert s.anthropic_headers == {"anthropic-workspace-id": "wrkspc_123"}
    client = _anthropic_client("sk-test", "wrkspc_123")
    assert client.default_headers["anthropic-workspace-id"] == "wrkspc_123"
    assert "anthropic-workspace-id" not in _anthropic_client("sk-test", None).default_headers
