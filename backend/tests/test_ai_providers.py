"""Per-person AI model: Claude (organisation or own key) or an OpenAI-compatible endpoint."""

import json

import anthropic
import httpx
import pytest
from sqlalchemy import select

from app.agent import providers
from app.agent.openai_compat import OpenAICompatClient, from_openai, to_openai_messages
from app.db.models import AccessGrant, AIEndpoint, AuditLog
from tests.test_admin_access import admin_login, clean_grants  # noqa: F401  (fixtures)
from tests.test_auth import FakeMsalApp, fake_msal  # noqa: F401  (autouse fixture)
from tests.test_router_reports_usage import _events

KEY = "sk-local-secret-123456"


def test_messages_and_tools_translate_both_ways():
    out = to_openai_messages(
        [{"type": "text", "text": "Be brief."}],
        [
            {"role": "user", "content": [{"type": "text", "text": "Who is Karim?"}]},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "x", "signature": "s"},
                    {"type": "text", "text": "Let me look."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "search_people",
                        "input": {"q": "Karim"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [{"type": "text", "text": "Karim, CFO"}],
                    },
                    {
                        "type": "document",
                        "title": "a.pdf",
                        "source": {"type": "base64", "data": "x"},
                    },
                ],
            },
        ],
    )
    assert out[0] == {"role": "system", "content": "Be brief."}
    assert out[1] == {"role": "user", "content": "Who is Karim?"}
    assert out[2]["content"] == "Let me look."
    assert out[2]["tool_calls"][0]["function"] == {
        "name": "search_people",
        "arguments": '{"q": "Karim"}',
    }
    assert out[3] == {"role": "tool", "tool_call_id": "toolu_1", "content": "Karim, CFO"}
    assert out[4]["role"] == "user" and "can't read" in out[4]["content"]

    message = from_openai(
        {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "<think>hmm</think>Checking.",
                        "tool_calls": [
                            {"id": "call:9", "function": {"name": "f", "arguments": '{"a": 1}'}}
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        },
        "qwen",
    )
    assert message.stop_reason == "tool_use"
    assert message.content[0].text == "Checking."  # reasoning removed
    assert message.content[1].id == "call_9" and message.content[1].input == {"a": 1}
    assert message.usage.input_tokens == 10


def _mock_endpoint(replies, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers.get("authorization"), json.loads(request.content)))
        reply = replies.pop(0)
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": {"message": "model not loaded"}})
        return httpx.Response(200, json=reply)

    return httpx.MockTransport(handler)


def _answer(text, tool=None):
    message = {"content": text}
    if tool:
        message["tool_calls"] = [{"id": "call_1", "function": tool}]
    return {"choices": [{"finish_reason": "tool_calls" if tool else "stop", "message": message}]}


async def test_endpoint_errors_look_like_sdk_errors():
    seen = []
    client = OpenAICompatClient(
        "http://llm.local/v1", "qwen", None, transport=_mock_endpoint([500], seen)
    )
    with pytest.raises(anthropic.APIStatusError) as caught:
        await client.beta.messages.create(
            model="x", max_tokens=10, messages=[{"role": "user", "content": "hi"}]
        )
    from app.agent.runtime import api_error_message

    assert "model not loaded" in api_error_message(caught.value)


@pytest.mark.usefixtures("clean_grants")
async def test_admin_sets_up_a_local_model_and_chat_uses_it(
    client, db, principal, admin_login, monkeypatch
):  # noqa: F811
    headers = {"x-csrf-token": admin_login}
    r = await client.post(
        "/api/v1/admin/ai-endpoints",
        json={
            "name": "Office GPU",
            "base_url": "http://10.0.0.5:8000/v1/chat/completions",
            "model": "qwen3-32b",
            "api_key": KEY,
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    endpoint = r.json()
    assert endpoint["base_url"] == "http://10.0.0.5:8000/v1" and endpoint["key_hint"] == "3456"
    assert KEY not in r.text
    row = await db.get(AIEndpoint, __import__("uuid").UUID(endpoint["id"]))
    assert row.api_key and KEY.encode() not in row.api_key  # encrypted at rest

    users = (await client.get("/api/v1/admin/users")).json()["users"]
    [me] = [u for u in users if u["principal_id"] == str(principal.id)]
    assert me["ai"]["provider"] == "org"
    r = await client.put(
        f"/api/v1/admin/users/{me['id']}/ai",
        json={"provider": "endpoint", "endpoint_id": endpoint["id"]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["set_by"] == "admin"

    # Chat now goes to the endpoint, with the endpoint's key, and tools work.
    seen = []
    transport = _mock_endpoint(
        [
            _answer("", {"name": "remember", "arguments": json.dumps({"fact": "Likes tea"})}),
            _answer("Noted: you like tea."),
        ],
        seen,
    )
    monkeypatch.setattr(
        providers,
        "endpoint_client",
        lambda e, key: OpenAICompatClient(
            e.base_url, e.model, key, tools=e.tools, transport=transport
        ),
    )
    models = (await client.get("/api/v1/chat/models")).json()
    assert models["models"] == [] and models["provider"]["label"] == "Office GPU"
    r = await client.post(
        "/api/v1/chat",
        json={
            "message": "Remember that I like tea and tell me a summary of my week",
            "model": "claude-opus-5-5",
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    events = _events(r.text)
    assert ("route", {"tier": "standard", "model": "Office GPU"}) in [
        (k, v) for k, v in events if k == "route"
    ] or any(k == "route" and v["model"] == "Office GPU" for k, v in events)
    assert "".join(v["text"] for k, v in events if k == "text") == "Noted: you like tea."
    assert seen[0][0] == f"Bearer {KEY}"
    first = seen[0][1]
    assert first["model"] == "qwen3-32b" and first["tools"]  # the endpoint's model, with tools
    assert "thinking" not in first and "betas" not in first
    assert seen[1][1]["messages"][-1]["role"] == "tool"

    # Deleting the endpoint moves people back to the organisation's Claude account.
    r = await client.delete(f"/api/v1/admin/ai-endpoints/{endpoint['id']}", headers=headers)
    assert r.json()["people_moved_to_org"] == 1
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.principal_id == principal.id))
    await db.refresh(grant)
    assert grant.ai_provider == "org" and grant.ai_endpoint_id is None
    actions = set(
        await db.scalars(select(AuditLog.action).where(AuditLog.action.like("admin.ai_%")))
    )
    assert {
        "admin.ai_endpoint_created",
        "admin.ai_model_set",
        "admin.ai_endpoint_deleted",
    } <= actions


@pytest.mark.usefixtures("clean_grants")
async def test_people_set_their_own_key(client, db, principal, admin_login):  # noqa: F811
    headers = {"x-csrf-token": admin_login}
    r = await client.get("/api/v1/me/ai")
    assert r.status_code == 200 and r.json()["provider"] == "org"
    # Claude with your own key needs a key.
    r = await client.put("/api/v1/me/ai", json={"provider": "anthropic"}, headers=headers)
    assert r.status_code == 422
    r = await client.put(
        "/api/v1/me/ai",
        json={"provider": "anthropic", "api_key": "sk-ant-my-own-key-9876"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {
        "provider": "anthropic",
        "endpoint_id": None,
        "has_key": True,
        "key_hint": "9876",
        "set_by": "user",
    }
    assert "sk-ant-my-own-key" not in (await client.get("/api/v1/me/ai")).text
    provider = await providers.provider_for(
        db, principal, __import__("app.core.config", fromlist=["x"]).get_settings()
    )
    assert provider.kind == "anthropic" and provider.client.api_key == "sk-ant-my-own-key-9876"
    # Switching provider drops the key that belonged to the old one.
    r = await client.put("/api/v1/me/ai", json={"provider": "org"}, headers=headers)
    assert r.json()["has_key"] is False
    # An endpoint must exist.
    r = await client.put(
        "/api/v1/me/ai",
        json={"provider": "endpoint", "endpoint_id": "00000000-0000-0000-0000-000000000000"},
        headers=headers,
    )
    assert r.status_code == 422


async def test_endpoint_urls_are_checked(client, login):
    assert providers.clean_base_url("https://llm.example.com/v1/") == "https://llm.example.com/v1"
    for bad in ("ftp://x/v1", "http://user:pw@x/v1", "http://x/v1?key=1", "not a url"):
        with pytest.raises(ValueError):
            providers.clean_base_url(bad)


async def test_endpoints_are_admin_only(client, login):
    assert (await client.get("/api/v1/admin/ai-endpoints")).status_code == 403
    r = await client.post(
        "/api/v1/admin/ai-endpoints",
        json={"name": "x", "base_url": "http://x:1/v1", "model": "m"},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 403
