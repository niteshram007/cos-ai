"""The monthly AI allowance on the organisation's key, and the work-only chat instruction."""

from __future__ import annotations

from datetime import datetime, timezone

from anthropic.types.beta import BetaTextBlock
from sqlalchemy import select

from app.agent import allowance
from app.agent.pricing import cost
from app.agent.prompts import light_system_prompt, system_prompt
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.core.config import get_settings
from app.db.models import ConversationMessage, Report
from tests.test_phase4_actions_redteam import ScriptedLLM
from tests.test_router_reports_usage import _events

BIG = {"input_tokens": 3_000_000, "output_tokens": 200_000}  # well over $10 on any Claude model


async def _ask(client, login, text):
    r = await client.post("/api/v1/chat", json={"message": text}, headers={"x-csrf-token": login})
    assert r.status_code == 200, r.text
    return _events(r.text)


async def test_chat_stops_at_the_allowance_and_says_so(client, login, db, principal, fake_redis):
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Paris.")], "end_turn")])
    app = client._transport.app
    app.dependency_overrides[get_llm_client] = app.dependency_overrides[get_chat_llm] = lambda: llm
    await _ask(client, login, "what is the capital of France?")
    row = await db.scalar(
        select(ConversationMessage)
        .where(ConversationMessage.role == "assistant")
        .order_by(ConversationMessage.id.desc())
    )
    assert row.meta["provider"] == "org"  # whose key paid is recorded
    assert cost("claude-opus-5-5", BIG) > 10
    row.meta = {**row.meta, "model": "claude-opus-5-5", "usage": BIG}
    await db.commit()
    for key in await fake_redis.keys("allowance:*"):
        await fake_redis.delete(key)

    events = await _ask(client, login, "what is the capital of Spain?")  # no model call left
    text = "".join(d.get("text", "") for e, d in events if e == "text")
    assert "this month's AI allowance ($10)" in text and "own Claude key" in text
    u = (await client.get("/api/v1/agent/usage")).json()
    assert u["allowance"]["reached"] is True and u["allowance"]["left_usd"] == 0
    # The notice is shown but isn't a reply, and doesn't count as spend.
    notice = await db.scalar(
        select(ConversationMessage)
        .where(ConversationMessage.role == "assistant")
        .order_by(ConversationMessage.id.desc())
    )
    assert notice.meta["kind"] == "notice"


async def test_what_counts(db, principal, monkeypatch, fake_redis):
    from app.agent import conversations

    now = datetime.now(timezone.utc)
    conv = await conversations.get_or_create(db, principal.id, None, "x")
    for provider in ("org", None, "anthropic", "endpoint"):
        db.add(
            ConversationMessage(
                conversation_id=conv.id,
                role="assistant",
                content=[],
                visible=True,
                meta={
                    "text": "ok",
                    "model": "claude-opus-5-5",
                    "usage": BIG,
                    "provider": provider,
                },
            )
        )
    db.add(
        Report(
            principal_id=principal.id,
            kind="manual",
            title="r",
            markdown="",
            period_start=now,
            period_end=now,
            model="claude-opus-5-5",
            usage=BIG,
        )
    )
    await db.commit()
    one = cost("claude-opus-5-5", BIG)
    # Org replies (and older ones without a provider) and the report; not own key or endpoint.
    assert abs(await allowance.month_spend(db, principal.id, now) - 3 * one) < 1e-6
    assert await allowance.reached(db, fake_redis, principal.id, now)
    monkeypatch.setattr(get_settings(), "ai_monthly_cap_usd", 0.0)  # 0 turns the cap off
    assert not await allowance.reached(db, fake_redis, principal.id, now)
    assert (
        allowance.renews_on(datetime(2026, 12, 18, tzinfo=timezone.utc))
        .isoformat()
        .startswith("2027-01-01")
    )


def test_work_only_instruction(principal, monkeypatch):
    assert "Claude app" in system_prompt(principal) and "## Work only" in system_prompt(principal)
    assert "Claude app" in light_system_prompt(principal)
    monkeypatch.setattr(get_settings(), "chat_work_only", False)
    assert "## Work only" not in system_prompt(principal)
    assert "Claude app" not in light_system_prompt(principal)
