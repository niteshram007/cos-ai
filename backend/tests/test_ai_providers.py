# ruff: noqa: F811  (pytest fixtures imported from other test modules)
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
    client,
    db,
    principal,
    admin_login,
    monkeypatch,  # noqa: F811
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
async def test_own_key_and_endpoint_wait_for_an_admin(
    client,
    db,
    principal,
    admin_login,
    monkeypatch,  # noqa: F811
):  # noqa: F811
    from app.api.v1 import ai_settings
    from app.core.config import get_settings

    headers = {"x-csrf-token": admin_login}
    checked = []

    async def fake_verify(key):
        checked.append(key)
        return None if key == "sk-ant-my-own-key-9876" else "Anthropic didn't accept this key."

    monkeypatch.setattr(ai_settings, "verify_claude_key", fake_verify)
    # Act as a regular person for Settings (admins' own changes apply at once; tested below).
    monkeypatch.setattr(ai_settings, "is_admin", lambda principal, grant: False)
    assert (await client.get("/api/v1/me/ai")).json()["provider"] == "org"

    # Only Claude keys, and only working ones.
    r = await client.put("/api/v1/me/ai", json={"provider": "anthropic"}, headers=headers)
    assert r.status_code == 422
    r = await client.put(
        "/api/v1/me/ai",
        json={"provider": "anthropic", "api_key": "sk-ant-wrong-0000"},
        headers=headers,
    )
    assert r.status_code == 422 and "didn't accept" in r.text
    r = await client.put(
        "/api/v1/me/ai",
        json={"provider": "anthropic", "api_key": "sk-ant-my-own-key-9876"},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    body = r.json()
    # Requested, not applied: the admin's choice (organisation Claude) still holds.
    assert body["provider"] == "org" and body["request"]["provider"] == "anthropic"
    assert body["request"]["key_hint"] == "9876" and "sk-ant-my-own" not in r.text
    settings = get_settings()
    assert (await providers.provider_for(db, principal, settings)).kind == "org"

    # The admin sees it and approves it; the key moves over and chat uses it.
    users = (await client.get("/api/v1/admin/users")).json()["users"]
    [me] = [u for u in users if u["principal_id"] == str(principal.id)]
    assert me["ai"]["request"]["provider"] == "anthropic"
    r = await client.post(f"/api/v1/admin/users/{me['id']}/ai/approve", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "anthropic" and r.json()["request"] is None
    grant = await db.scalar(
        select(AccessGrant).where(AccessGrant.id == __import__("uuid").UUID(me["id"]))
    )
    await db.refresh(grant)
    provider = await providers.provider_for(db, principal, settings)
    assert provider.kind == "anthropic" and provider.client.api_key == "sk-ant-my-own-key-9876"

    # Your own local endpoint: anything is accepted, nothing is checked, it waits for approval.
    r = await client.put(
        "/api/v1/me/ai",
        json={
            "provider": "custom",
            "base_url": "http://192.168.1.20:11434/v1",
            "model": "llama3.1:8b",
            "api_key": "anything",
        },
        headers=headers,
    )
    assert r.status_code == 202, r.text
    assert r.json()["provider"] == "anthropic"  # still the approved one
    assert checked == ["sk-ant-wrong-0000", "sk-ant-my-own-key-9876"]  # no check for endpoints

    seen = []
    transport = _mock_endpoint([_answer("OK")], seen)
    real = ai_settings.OpenAICompatClient
    monkeypatch.setattr(
        ai_settings,
        "OpenAICompatClient",
        lambda base, model, key, tools=False: real(
            base, model, key, tools=tools, transport=transport
        ),
    )
    r = await client.post(f"/api/v1/admin/users/{me['id']}/ai/test-request", headers=headers)
    assert r.json()["ok"] is True, r.text
    assert seen[0][0] == "Bearer anything" and seen[0][1]["model"] == "llama3.1:8b"
    r = await client.post(f"/api/v1/admin/users/{me['id']}/ai/approve", headers=headers)
    assert r.json()["provider"] == "custom"
    assert r.json()["custom"] == {
        "base_url": "http://192.168.1.20:11434/v1",
        "model": "llama3.1:8b",
        "tools": True,
    }
    await db.refresh(grant)
    provider = await providers.provider_for(db, principal, settings)
    assert provider.kind == "custom" and provider.is_endpoint and provider.label == "llama3.1:8b"

    # A request can be withdrawn, or rejected by the admin.
    await client.put("/api/v1/me/ai", json={"provider": "org"}, headers=headers)
    r = await client.delete("/api/v1/me/ai/request", headers=headers)
    assert r.json()["request"] is None
    await client.put("/api/v1/me/ai", json={"provider": "org"}, headers=headers)
    r = await client.post(f"/api/v1/admin/users/{me['id']}/ai/reject", headers=headers)
    assert r.json()["request"] is None and r.json()["provider"] == "custom"
    actions = set(await db.scalars(select(AuditLog.action).where(AuditLog.action.like("%ai_%"))))
    assert {
        "ai_model_requested",
        "admin.ai_request_approved",
        "admin.ai_request_rejected",
        "ai_model_request_cancelled",
    } <= actions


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


async def _stale_sign_in(fake_redis, client):
    """Make the signed-in session old, so a "confirm it's you" check would refuse it."""
    from dataclasses import replace

    from app.auth.sessions import SessionStore

    store = SessionStore(fake_redis, 3600)
    sid = client.cookies.get("cos_session")
    data = await store.get(sid)
    await store.update(sid, replace(data, auth_at=0.0))


@pytest.mark.usefixtures("clean_grants")
async def test_admins_own_model_applies_at_once_without_confirming(  # noqa: F811
    client, db, principal, admin_login, fake_redis, monkeypatch
):
    from app.api.v1 import ai_settings
    from app.core.config import get_settings

    headers = {"x-csrf-token": admin_login}
    await _stale_sign_in(fake_redis, client)

    async def fake_verify(key):
        return None

    monkeypatch.setattr(ai_settings, "verify_claude_key", fake_verify)
    r = await client.put(
        "/api/v1/me/ai",
        json={"provider": "anthropic", "api_key": "sk-ant-admin-own-1111"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True and r.json()["provider"] == "anthropic"
    assert r.json()["request"] is None

    # Switching to a local server without a key drops the Claude key (never sent there).
    r = await client.put(
        "/api/v1/me/ai",
        json={
            "provider": "custom",
            "base_url": "http://172.16.5.222:11434/v1",
            "model": "qwen3.5:2b",
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "custom" and body["has_key"] is False
    assert body["custom"]["model"] == "qwen3.5:2b"
    grant = await db.scalar(select(AccessGrant).where(AccessGrant.principal_id == principal.id))
    await db.refresh(grant)
    provider = await providers.provider_for(db, principal, get_settings())
    assert provider.kind == "custom" and provider.label == "qwen3.5:2b"

    # Organisation endpoints and per-person settings work without confirming too.
    r = await client.post(
        "/api/v1/admin/ai-endpoints",
        json={
            "name": "Local Qwen",
            "base_url": "http://172.16.5.222:11434/v1",
            "model": "qwen3.5:2b",
        },
        headers=headers,
    )
    assert r.status_code in (200, 201), r.text
    actions = set(await db.scalars(select(AuditLog.action)))
    assert "ai_model_changed" in actions


@pytest.mark.usefixtures("clean_grants")
async def test_new_person_gets_their_own_key_at_creation(  # noqa: F811
    client, db, principal, admin_login, monkeypatch
):
    from app.agent import providers as prov
    from app.api.v1 import ai_settings  # noqa: F401

    headers = {"x-csrf-token": admin_login}

    async def fake_verify(key):
        return None if key.endswith("good") else "Anthropic didn't accept this key."

    monkeypatch.setattr(prov, "verify_claude_key", fake_verify)
    r = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "bad.key@contoso.example",
            "ai": {"provider": "anthropic", "api_key": "sk-ant-x-bad"},
        },
        headers=headers,
    )
    assert r.status_code == 422 and "didn't accept" in r.text
    assert (
        await db.scalar(select(AccessGrant).where(AccessGrant.email == "bad.key@contoso.example"))
        is None
    )

    r = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "analyst@contoso.example",
            "ai": {"provider": "anthropic", "api_key": "sk-ant-x-good"},
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["ai"]["provider"] == "anthropic" and created["ai"]["key_hint"] == "good"
    assert created["ai"]["set_by"] == "admin" and "sk-ant-x-good" not in r.text

    r = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "local.user@contoso.example",
            "ai": {
                "provider": "custom",
                "base_url": "http://172.16.5.222:11434/v1",
                "model": "qwen3.5:2b",
                "api_key": "anything",
            },
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    assert r.json()["ai"]["custom"]["base_url"] == "http://172.16.5.222:11434/v1"
    assert r.json()["ai"]["has_key"] is True


async def test_endpoint_is_asked_not_to_think_and_retried_without_if_refused():
    from app.agent import openai_compat

    seen: list = []
    client = OpenAICompatClient(
        "http://ollama.test:11434/v1",
        "qwen3.5:2b",
        None,
        transport=_mock_endpoint([_answer("Hi")], seen),
    )
    reply = await client.messages.create(
        model="x", max_tokens=100, messages=[{"role": "user", "content": "Hello"}]
    )
    assert seen[0][1]["reasoning_effort"] == "none" and reply.content[0].text == "Hi"

    # A server that rejects the option is asked again without it, and remembered.
    seen.clear()
    strict = OpenAICompatClient(
        "http://vllm.test/v1",
        "m",
        None,
        transport=_mock_endpoint([400, _answer("Hi"), _answer("Again")], seen),
    )
    await strict.messages.create(
        model="x", max_tokens=100, messages=[{"role": "user", "content": "Hello"}]
    )
    assert "reasoning_effort" in seen[0][1] and "reasoning_effort" not in seen[1][1]
    await strict.messages.create(
        model="x", max_tokens=100, messages=[{"role": "user", "content": "Hello"}]
    )
    assert len(seen) == 3 and "reasoning_effort" not in seen[2][1]
    openai_compat._NO_THINK_REJECTED.discard("http://vllm.test/v1")
