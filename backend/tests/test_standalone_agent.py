# ruff: noqa: E501
"""The agent without Microsoft 365: users who sign in by password or link and never connect it."""

import pytest
from anthropic.types.beta import BetaTextBlock

from app.actions.tools import ACTION_TOOLS
from app.agent.capabilities import MICROSOFT_TOOLS, microsoft_connected, tools_for
from app.agent.prompts import system_prompt
from app.agent.tools.memory_tools import MEMORY_TOOLS
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.auth.token_store import TokenCacheStore, get_cipher
from app.core.config import get_settings
from tests.test_phase4_actions_redteam import ScriptedLLM


async def test_connection_follows_token_cache_and_entra(db, principal, monkeypatch):
    assert await microsoft_connected(db, principal.id) is False
    import msal

    await TokenCacheStore(db, get_cipher()).save(
        principal.id, msal.SerializableTokenCache(), force=True
    )
    await db.commit()
    assert await microsoft_connected(db, principal.id) is True
    monkeypatch.setattr(get_settings(), "entra_client_id", "")
    assert await microsoft_connected(db, principal.id) is False


def test_tools_and_prompt_without_microsoft(principal):
    names = {t.name for t in tools_for([*MEMORY_TOOLS, *ACTION_TOOLS], connected=False)}
    assert names and not names & MICROSOFT_TOOLS
    assert "search_memory" in names
    assert {t.name for t in tools_for(ACTION_TOOLS, connected=True)} >= {"send_email"}
    assert "Not connected" in system_prompt(principal, microsoft_connected=False)
    assert "Outlook email and calendar" in system_prompt(principal)


@pytest.mark.no_microsoft
async def test_chat_without_microsoft_offers_no_microsoft_tools(client, login):
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Here is a plan.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat", json={"message": "Plan my week"}, headers={"x-csrf-token": login}
    )
    assert r.status_code == 200 and "Here is a plan." in r.text
    sent = {t["name"] for t in llm.calls[0]["tools"]}
    assert not sent & MICROSOFT_TOOLS
    assert "Not connected" in llm.calls[0]["system"][0]["text"]
