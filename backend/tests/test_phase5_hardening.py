# ruff: noqa: E501
"""Phase 5 wiring: metrics endpoint, chat rate limit, private events, key rotation fallback,
retention purge and redaction of agent tool output."""

import base64
import json
from datetime import datetime, timedelta, timezone

import msal
from sqlalchemy import select

from app.agent.tools.memory_tools import GetItemInput, get_item_tool
from app.agent.tools.registry import ToolContext
from app.auth import token_store
from app.auth.token_store import TokenCacheStore
from app.connectors.base import NormalizedItem, PersonRef
from app.connectors.microsoft.calendar import normalize_event
from app.core.config import get_settings
from app.core.crypto import EnvelopeCipher, LocalKeyProvider
from app.db.models import SourceItem
from app.ingestion.service import make_pipeline
from app.workers import tasks


async def test_metrics_endpoint_counts_webhooks(client):
    await client.post("/api/v1/webhooks/graph", params={"validationToken": "x"})
    body = (await client.get("/metrics")).text
    assert (
        'cos_webhook_notifications_total{result="validation"}' in body
        or "webhook_notifications_total" in body
    )
    assert "http_request" in body


async def test_chat_rate_limit(client, login, monkeypatch):
    monkeypatch.setattr(get_settings(), "chat_rate_limit_per_10min", 1)
    from app.api.v1.chat import get_chat_llm, get_llm_client

    class Never:
        beta = None

    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: Never()
    # First request is admitted (it will fail inside the stream, which is fine); second is limited.
    await client.post("/api/v1/chat", json={"message": "hi"}, headers={"x-csrf-token": login})
    r = await client.post("/api/v1/chat", json={"message": "hi"}, headers={"x-csrf-token": login})
    assert r.status_code == 429


def test_private_event_is_stripped_before_ingestion():
    item = normalize_event(
        {
            "id": "p1",
            "subject": "Hospital appointment",
            "body": {"contentType": "text", "content": "Diagnosis details"},
            "sensitivity": "private",
            "start": {"dateTime": "2026-11-27T10:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": "2026-11-27T11:00:00.0000000", "timeZone": "UTC"},
            "attendees": [{"emailAddress": {"address": "dr@clinic.example"}}],
        }
    )
    assert item.subject == "Private appointment" and item.body_text == "" and item.people == []
    assert item.extra["private"] is True


async def test_token_cache_survives_key_rotation(db, principal, monkeypatch):
    old_key, new_key = b"o" * 32, b"n" * 32
    old_cipher = EnvelopeCipher(LocalKeyProvider({"v0": old_key}, "v0"))
    cache = msal.SerializableTokenCache()
    cache.deserialize('{"RefreshToken": {"k": {"secret": "rt"}}}')
    await TokenCacheStore(db, old_cipher).save(principal.id, cache, force=True)
    await db.commit()

    s = get_settings()
    monkeypatch.setattr(s, "token_encryption_key", base64.b64encode(new_key).decode())
    monkeypatch.setattr(s, "token_encryption_key_version", "v1")
    token_store.get_cipher.cache_clear()
    try:
        # Without the previous key: fails closed to an empty cache (re-auth), no crash.
        monkeypatch.setattr(s, "token_encryption_previous_keys", "")
        token_store.get_cipher.cache_clear()
        assert TokenCacheStore(db, token_store.get_cipher()).__class__  # constructs
        empty = await TokenCacheStore(db, token_store.get_cipher()).load(principal.id)
        assert "rt" not in empty.serialize()
        # With the previous key configured: still readable during rotation.
        monkeypatch.setattr(
            s, "token_encryption_previous_keys", "v0:" + base64.b64encode(old_key).decode()
        )
        token_store.get_cipher.cache_clear()
        loaded = await TokenCacheStore(db, token_store.get_cipher()).load(principal.id)
        assert "rt" in loaded.serialize()
    finally:
        token_store.get_cipher.cache_clear()


async def test_retention_purges_old_items(db, principal, monkeypatch):
    now = datetime.now(timezone.utc)
    pipe = make_pipeline(db, principal, None)
    await pipe.upsert(
        [
            NormalizedItem(
                source="mail",
                external_id="ancient",
                occurred_at=now - timedelta(days=400),
                subject="old",
                body_text="old",
                people=[PersonRef("a@b.example", "A", "from")],
            ),
            NormalizedItem(
                source="mail",
                external_id="fresh",
                occurred_at=now - timedelta(days=1),
                subject="new",
                body_text="new",
                people=[PersonRef("a@b.example", "A", "from")],
            ),
        ]
    )
    await pipe.commit()
    monkeypatch.setattr(get_settings(), "retention_days", 365)
    result = await tasks._retention()
    assert result["items"] >= 1
    remaining = set(
        (
            await db.scalars(
                select(SourceItem.external_id).where(SourceItem.principal_id == principal.id)
            )
        ).all()
    )
    assert "fresh" in remaining and "ancient" not in remaining


async def test_agent_tool_output_is_redacted(db, principal):
    pipe = make_pipeline(db, principal, None)
    await pipe.upsert(
        [
            NormalizedItem(
                source="mail",
                external_id="secret",
                occurred_at=datetime.now(timezone.utc),
                subject="Login",
                body_text="Your verification code is 482913. Card 4111 1111 1111 1111.",
                people=[PersonRef("it@contoso.example", "IT", "from")],
            )
        ]
    )
    await pipe.commit()
    item = await db.scalar(
        select(SourceItem).where(
            SourceItem.external_id == "secret", SourceItem.principal_id == principal.id
        )
    )
    out = await get_item_tool(
        ToolContext(db=db, principal=principal, embedder=None), GetItemInput(id=str(item.id))
    )
    text = json.dumps(out)
    assert "482913" not in text and "4111 1111 1111 1111" not in text
    assert item.body_text and "482913" in item.body_text  # stored data stays intact
