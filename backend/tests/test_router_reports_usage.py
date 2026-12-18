# ruff: noqa: E501
"""Cost-aware routing, daily reports, and the usage meter."""

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from anthropic.types.beta import BetaTextBlock
from sqlalchemy import delete, select

from app.agent.pricing import cost
from app.agent.router import arithmetic, route
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.db.models import AccessGrant, ConversationMessage, Report, Task
from app.intelligence.reports import due_slot, generate
from app.taskengine import state as S
from tests.test_phase4_actions_redteam import ScriptedLLM


def _r(msg, **kw):
    base = {
        "first_name": "Nitesh",
        "has_attachments": False,
        "history_has_tools": False,
        "new_conversation": True,
    }
    return route(msg, **{**base, **kw})


def test_routing_rules():
    assert _r("hi").tier == "local" and _r("Good evening!").reply.startswith("Good evening, Nitesh")
    assert _r("thank you!").tier == "local"
    assert _r("what is 12*(3+4)?").reply == "12 * (3 + 4) = 84"
    assert (
        arithmetic("10/0") is None
        and arithmetic("2^999999") is None
        and arithmetic("hello 2") is None
    )
    assert _r("what is the capital of France?").tier == "light"
    assert _r("what is the capital of France?", history_has_tools=True).tier == "standard"
    assert (
        _r("ok", new_conversation=False).tier == "standard"
    )  # a confirmation needs the full agent
    assert _r("What's on my calendar today?").tier == "standard"
    assert _r("Polish my résumé into a PDF").tier == "deep"
    assert _r("anything", has_attachments=True).tier == "deep"
    assert _r("x " * 400).tier == "deep"


def _events(text):
    return [
        (c.split("\n")[0][7:], json.loads(c.split("\n")[1][6:])) for c in text.strip().split("\n\n")
    ]


async def test_local_replies_make_no_ai_call(client, login, db):
    class Never:
        beta = SimpleNamespace(
            messages=SimpleNamespace(
                stream=lambda **kw: (_ for _ in ()).throw(AssertionError("called"))
            )
        )

    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: Never()
    r = await client.post(
        "/api/v1/chat", json={"message": "what is 2+2"}, headers={"x-csrf-token": login}
    )
    ev = _events(r.text)
    assert ("route", {"tier": "local", "model": None}) in ev and (
        "text",
        {"text": "2 + 2 = 4"},
    ) in ev
    conv = next(d["id"] for k, d in ev if k == "conversation")
    view = (await client.get(f"/api/v1/chat/conversations/{conv}")).json()["messages"]
    assert [m["text"] for m in view] == ["what is 2+2", "2 + 2 = 4"]


async def test_light_and_deep_routes_choose_model_effort_and_tools(client, login):
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Paris.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "what is the capital of France?"},
        headers={"x-csrf-token": login},
    )
    assert ("route", {"tier": "light", "model": "claude-haiku-5-5"}) in _events(r.text)
    light = llm.calls[0]
    assert (
        light["model"] == "claude-haiku-5-5" and "tools" not in light and "fallbacks" not in light
    )
    assert light["output_config"] == {"effort": "low"} and light["max_tokens"] == 4000
    assert "COS AI" in light["system"][0]["text"]

    llm2 = ScriptedLLM([([BetaTextBlock(type="text", text="Here's the plan.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm2
    await client.post(
        "/api/v1/chat",
        json={"message": "Draft a launch plan for Q1"},
        headers={"x-csrf-token": login},
    )
    deep = llm2.calls[0]
    assert (
        deep["model"] == "claude-opus-5-5"
        and deep["output_config"] == {"effort": "high"}
        and deep["tools"]
    )

    llm3 = ScriptedLLM([([BetaTextBlock(type="text", text="Nothing today.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm3
    await client.post(
        "/api/v1/chat", json={"message": "anything urgent for me?"}, headers={"x-csrf-token": login}
    )
    assert llm3.calls[0]["output_config"] == {"effort": "medium"}


# --- reports -----------------------------------------------------------------------------
def test_due_slots_follow_the_users_timezone():
    p = SimpleNamespace(timezone="Asia/Kolkata")
    at = lambda h, m: datetime(2026, 11, 30, h, m, tzinfo=timezone.utc)  # noqa: E731
    assert due_slot(p, at(3, 35)) == ("morning", datetime(2026, 11, 30).date())  # 09:05 IST
    assert due_slot(p, at(10, 35)) == ("afternoon", datetime(2026, 11, 30).date())  # 16:05 IST
    assert due_slot(p, at(8, 0)) is None  # 13:30 IST
    assert due_slot(p, at(1, 0)) is None  # 06:30 IST


class ReportLLM:
    def __init__(self):
        self.calls = []

        async def create(**kw):
            self.calls.append(kw)
            return SimpleNamespace(
                content=[
                    SimpleNamespace(
                        type="text",
                        text="## Summary\nGood progress.\n\n## Accomplished\n- Launch checklist",
                    )
                ],
                usage=SimpleNamespace(
                    model_dump=lambda mode: {"input_tokens": 900, "output_tokens": 120}
                ),
            )

        self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))


async def test_quiet_report_needs_no_ai_and_active_report_uses_the_light_model(
    db, principal, fake_redis
):
    await db.execute(delete(Report).where(Report.principal_id == principal.id))
    llm = ReportLLM()
    quiet = await generate(db, fake_redis, principal, kind="morning", client=llm)
    assert "quiet period" in quiet.markdown.lower() and llm.calls == [] and quiet.model is None

    db.add(
        Task(
            principal_id=principal.id,
            title="Launch checklist",
            goal="g",
            state=S.COMPLETED,
            result={"summary": "24 items"},
        )
    )
    db.add(
        Task(principal_id=principal.id, title="Vendor review", goal="g", state=S.AWAITING_APPROVAL)
    )
    await db.commit()
    report = await generate(db, fake_redis, principal, kind="afternoon", client=llm)
    assert (
        report.model == "claude-haiku-5-5"
        and report.stats["completed_tasks"] == 1
        and report.stats["pending_tasks"] >= 1
    )
    sent = llm.calls[0]
    assert sent["model"] == "claude-haiku-5-5" and sent["output_config"] == {"effort": "low"}
    facts = sent["messages"][0]["content"]
    assert "Launch checklist" in facts and "Vendor review" in facts
    assert report.period_start >= quiet.period_end  # each report covers the time since the last


async def test_reports_api(client, login, db, principal, fake_redis):
    await db.execute(delete(Report).where(Report.principal_id == principal.id))
    await db.commit()
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: ReportLLM()
    h = {"x-csrf-token": login}
    r = await client.post("/api/v1/reports/generate", headers=h)
    assert r.status_code == 201 and r.json()["kind"] == "manual"
    assert (await client.post("/api/v1/reports/generate", headers=h)).status_code == 429
    listed = (await client.get("/api/v1/reports")).json()["reports"]
    assert listed[0]["id"] == r.json()["id"]
    assert (await client.get(f"/api/v1/reports/{r.json()['id']}")).json()["stats"][
        "completed_tasks"
    ] >= 0
    assert (await client.get(f"/api/v1/reports/{uuid.uuid4()}")).status_code == 404


async def test_scheduled_job_makes_one_report_per_slot(db, principal, fake_redis, monkeypatch):
    from app.workers import tasks as worker

    await db.execute(delete(Report).where(Report.principal_id == principal.id))
    await db.execute(delete(AccessGrant))
    db.add(AccessGrant(email=principal.email.lower(), status="active", principal_id=principal.id))
    principal.timezone = "UTC"
    await db.commit()
    fixed = datetime(2026, 11, 30, 9, 5, tzinfo=timezone.utc)

    class FixedDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    monkeypatch.setattr(worker, "datetime", FixedDT)
    monkeypatch.setattr(worker.get_settings(), "anthropic_api_key", None)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def session():
        yield db

    @asynccontextmanager
    async def redis():
        yield fake_redis

    monkeypatch.setattr(worker, "worker_session", session)
    monkeypatch.setattr(worker, "worker_redis", redis)
    assert await worker._reports_due() == 1
    assert await worker._reports_due() == 0  # already made for this slot
    rows = list(await db.scalars(select(Report).where(Report.principal_id == principal.id)))
    assert [(r.kind, str(r.slot_date)) for r in rows] == [("morning", "2026-11-30")]
    await db.execute(delete(AccessGrant))
    await db.commit()


# --- usage ---------------------------------------------------------------------------------
def test_cost_estimates():
    assert cost("claude-opus-5-5", {"input_tokens": 1_000_000}) == 4.0
    assert cost("claude-haiku-5-5", {"input_tokens": 1_000_000, "output_tokens": 1_000_000}) == 0.6
    assert cost(None, None) == 0.0


async def test_usage_meter(client, login, db):
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Paris.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    await client.post("/api/v1/chat", json={"message": "hi"}, headers={"x-csrf-token": login})
    await client.post(
        "/api/v1/chat",
        json={"message": "what is the capital of France?"},
        headers={"x-csrf-token": login},
    )
    # Fake usage on the stored light reply, as the real API would report it.
    row = await db.scalar(
        select(ConversationMessage)
        .where(ConversationMessage.meta["tier"].astext == "light")
        .order_by(ConversationMessage.id.desc())
    )
    row.meta = {
        **row.meta,
        "model": "claude-haiku-5-5",
        "usage": {"input_tokens": 2000, "output_tokens": 100},
    }
    await db.commit()
    u = (await client.get("/api/v1/agent/usage")).json()
    assert u["today"]["by_tier"]["local"] >= 1 and u["today"]["by_tier"]["light"] >= 1
    assert u["today"]["input_tokens"] >= 2000 and u["today"]["cost_usd"] > 0
    assert u["month"]["requests"] >= u["today"]["requests"]
