# ruff: noqa: E501
"""Phase 6: task state machine + runner, device pairing/auth, realtime bus and WebSockets."""

import asyncio
import base64
import contextlib
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpx_ws import aconnect_ws
from httpx_ws.transport import ASGIWebSocketTransport
from sqlalchemy import select

from app.connectors.microsoft import factory
from app.db.models import Approval, Device, Notification, Task, TaskEvent, TaskStep
from app.devices.service import auth_message, verify_token
from app.realtime.bus import (
    call_device_tool,
    deliver_tool_result,
    device_channel,
    is_online,
    mark_online,
)
from app.taskengine import state as S
from app.taskengine.enqueue import get_task_enqueue
from app.taskengine.runner import run_task
from app.taskengine.service import TaskService, control_key

PLAN = {
    "summary": "Find the Q3 budget email and summarise it.",
    "steps": [{"description": "Search mail", "tool_hint": "search_memory"}],
    "needs_ceo_confirmation": False,
    "risk_notes": [],
}


class FakeLLM:
    """Structured `create` (planning) + scripted streaming turns (execution)."""

    def __init__(self, turns=(), plan=None):
        self.turns = list(turns)
        self.plan = plan or PLAN
        self.creates, self.streams = [], []
        self.beta = SimpleNamespace(
            messages=SimpleNamespace(create=self._create, stream=self._stream)
        )

    async def _create(self, **kw):
        self.creates.append(kw)
        return SimpleNamespace(
            content=[BetaTextBlock(type="text", text=json.dumps(self.plan))],
            stop_reason="end_turn",
            usage=None,
        )

    def _stream(self, **kw):
        self.streams.append(kw)
        blocks, stop = self.turns.pop(0)
        message = SimpleNamespace(
            content=blocks,
            stop_reason=stop,
            model="claude-opus-5-5",
            usage=SimpleNamespace(
                model_dump=lambda mode=None: {"input_tokens": 100, "output_tokens": 20}
            ),
        )

        class Stream:
            async def __aenter__(s):
                return s

            async def __aexit__(s, *a):
                return False

            def __aiter__(s):
                async def gen():
                    for b in blocks:
                        if b.type == "text":
                            yield SimpleNamespace(type="text", text=b.text)
                        elif b.type == "tool_use":
                            yield SimpleNamespace(type="content_block_start", content_block=b)

                return gen()

            async def get_final_message(s):
                return message

        return Stream()


def done(text="Done: summarised the budget email."):
    return ([BetaTextBlock(type="text", text=text)], "end_turn")


class Enq:
    def __init__(self):
        self.calls = []

    async def __call__(self, task_id, countdown=0):
        self.calls.append((task_id, countdown))


@pytest.fixture(autouse=True)
def fake_delegated_token(monkeypatch):
    async def token(store, principal_id, scopes=None):
        return "t"

    monkeypatch.setattr(factory, "acquire_delegated_token", token)


# --- state machine -----------------------------------------------------------------------
def test_state_machine_matches_diagram():
    diagram = {
        (S.CREATED, S.PLANNING),
        (S.PLANNING, S.READY),
        (S.PLANNING, S.AWAITING_APPROVAL),
        (S.READY, S.RUNNING),
        (S.RUNNING, S.AWAITING_APPROVAL),
        (S.AWAITING_APPROVAL, S.READY),
        (S.AWAITING_APPROVAL, S.REJECTED),
        (S.RUNNING, S.PAUSED),
        (S.PAUSED, S.RUNNING),
        (S.RUNNING, S.FAILED),
        (S.FAILED, S.RETRY),
        (S.RETRY, S.RUNNING),
        (S.RUNNING, S.COMPLETED),
    }
    for frm, to in diagram:
        assert S.can_transition(frm, to), (frm, to)
    for terminal in S.TERMINAL:
        assert not S.ALLOWED[terminal]
    assert not S.can_transition(S.CREATED, S.RUNNING)
    assert not S.can_transition(S.COMPLETED, S.RUNNING)
    with pytest.raises(S.IllegalTransition):
        S.check(S.REJECTED, S.READY)


# --- runner ---------------------------------------------------------------------------------
async def _task(db, fake_redis, principal, enq, **kw):
    svc = TaskService(db, fake_redis, enq)
    return await svc.create(
        principal.id, goal=kw.pop("goal", "Summarise the Q3 budget email"), **kw
    )


async def test_auto_task_runs_to_completion(db, fake_redis, principal):
    enq = Enq()
    task = await _task(db, fake_redis, principal, enq)
    assert enq.calls == [(task.id, 0)]
    llm = FakeLLM(
        [
            (
                [
                    BetaToolUseBlock(
                        type="tool_use", id="t1", name="search_memory", input={"query": "Q3 budget"}
                    )
                ],
                "tool_use",
            ),
            done(),
        ]
    )
    final = await run_task(db, fake_redis, llm, task.id, enq)
    assert final == S.COMPLETED
    task = await db.get(Task, task.id, populate_existing=True)
    assert task.result["summary"].startswith("Done:") and task.plan["summary"].startswith("Find")
    # Two Opus calls of 100 input + 20 output tokens: 2 x (100 x $4 + 20 x $20) / 1M.
    assert task.usage == {"steps": 1, "tokens": 240, "cost_usd": 0.0016}
    states = [
        e.data["to"]
        for e in await db.scalars(
            select(TaskEvent)
            .where(TaskEvent.task_id == task.id, TaskEvent.type == "state")
            .order_by(TaskEvent.id)
        )
    ]
    assert states == [S.PLANNING, S.READY, S.RUNNING, S.COMPLETED]
    steps = (
        await db.scalars(
            select(TaskStep).where(TaskStep.task_id == task.id).order_by(TaskStep.index)
        )
    ).all()
    assert [(s.kind, s.tool, s.state) for s in steps] == [
        ("plan", None, "done"),
        ("tool", "search_memory", "done"),
    ]
    assert llm.creates[0]["output_config"]["format"]["type"] == "json_schema"
    assert llm.streams[0]["messages"][0]["content"][0]["text"].count("Plan:") == 1
    note = await db.scalar(
        select(Notification).where(Notification.dedupe_key == f"taskdone:{task.id}")
    )
    assert note.link == f"/app/tasks/{task.id}"


async def test_plan_approval_then_resume_via_api(db, fake_redis, principal, client, login):
    enq = Enq()
    client._transport.app.dependency_overrides[get_task_enqueue] = lambda: enq
    task = await _task(db, fake_redis, principal, enq, autonomy="ask_plan")
    assert await run_task(db, fake_redis, FakeLLM(), task.id, enq) == S.AWAITING_APPROVAL
    approval = await db.scalar(select(Approval).where(Approval.task_id == task.id))
    assert approval.tool == "task_plan" and approval.payload["plan"]["steps"]

    assert (
        await client.post(
            f"/api/v1/approvals/{approval.id}/approve",
            json={"payload": {"x": 1}},
            headers={"x-csrf-token": login},
        )
    ).status_code == 422
    r = await client.post(
        f"/api/v1/approvals/{approval.id}/approve", json={}, headers={"x-csrf-token": login}
    )
    assert (
        r.status_code == 200
        and r.json()["status"] == "executed"
        and r.json()["task_id"] == str(task.id)
    )
    assert (await db.get(Task, task.id, populate_existing=True)).state == S.READY
    assert enq.calls[-1] == (task.id, 0)
    assert await run_task(db, fake_redis, FakeLLM([done()]), task.id, enq) == S.COMPLETED


async def test_llm_requested_confirmation_forces_plan_approval(db, fake_redis, principal):
    enq = Enq()
    task = await _task(
        db, fake_redis, principal, enq, goal="Email all customers about the price rise"
    )
    risky = {**PLAN, "needs_ceo_confirmation": True, "risk_notes": ["Sends external email"]}
    assert await run_task(db, fake_redis, FakeLLM(plan=risky), task.id, enq) == S.AWAITING_APPROVAL
    approval = await db.scalar(select(Approval).where(Approval.task_id == task.id))
    assert approval.warnings == ["Sends external email"]


async def test_step_approval_rejected_rejects_task(db, fake_redis, principal, client, login):
    from tests.test_phase4_actions_redteam import _seed

    await _seed(db, principal)
    enq = Enq()
    client._transport.app.dependency_overrides[get_task_enqueue] = lambda: enq
    task = await _task(db, fake_redis, principal, enq, goal="Email asha@acme.com the pricing")
    llm = FakeLLM(
        [
            (
                [
                    BetaToolUseBlock(
                        type="tool_use",
                        id="s1",
                        name="send_email",
                        input={
                            "to": ["asha@acme.com"],
                            "subject": "Pricing",
                            "body": "Attached.",
                            "rationale": "asked",
                        },
                    )
                ],
                "tool_use",
            ),
            done("Queued the email for your approval."),
        ]
    )
    assert await run_task(db, fake_redis, llm, task.id, enq) == S.AWAITING_APPROVAL
    approval = await db.scalar(
        select(Approval).where(Approval.task_id == task.id, Approval.tool == "send_email")
    )
    step = await db.scalar(select(TaskStep).where(TaskStep.approval_id == approval.id))
    assert step.state == "awaiting_approval"
    r = await client.post(
        f"/api/v1/approvals/{approval.id}/reject",
        json={"reason": "no"},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 200
    assert (await db.get(Task, task.id, populate_existing=True)).state == S.REJECTED


async def test_pause_resume_and_cancel(db, fake_redis, principal, client, login):
    enq = Enq()
    client._transport.app.dependency_overrides[get_task_enqueue] = lambda: enq
    task = await _task(db, fake_redis, principal, enq)
    # Pause requested while still planning: the runner parks it before execution starts.
    r = await client.post(f"/api/v1/tasks/{task.id}/pause", headers={"x-csrf-token": login})
    assert r.status_code == 200 and r.json()["state"] == S.CREATED
    assert await run_task(db, fake_redis, FakeLLM(), task.id, enq) == S.PAUSED
    r = await client.post(f"/api/v1/tasks/{task.id}/resume", headers={"x-csrf-token": login})
    assert r.status_code == 200 and await fake_redis.get(control_key(task.id)) is None
    assert await run_task(db, fake_redis, FakeLLM([done()]), task.id, enq) == S.COMPLETED
    assert (
        await client.post(f"/api/v1/tasks/{task.id}/cancel", headers={"x-csrf-token": login})
    ).status_code == 409

    other = await _task(db, fake_redis, principal, enq, goal="Something else")
    r = await client.post(f"/api/v1/tasks/{other.id}/cancel", headers={"x-csrf-token": login})
    assert r.json()["state"] == S.CANCELLED
    assert await run_task(db, fake_redis, FakeLLM(), other.id, enq) == S.CANCELLED

    detail = (await client.get(f"/api/v1/tasks/{task.id}")).json()
    assert (
        detail["state"] == S.COMPLETED and detail["steps"][0]["kind"] == "plan" and detail["events"]
    )
    listing = (await client.get("/api/v1/tasks", params={"state": "finished"})).json()["tasks"]
    assert {t["id"] for t in listing} >= {str(task.id), str(other.id)}


async def test_failure_auto_retries_then_fails(db, fake_redis, principal, monkeypatch):
    enq = Enq()
    task = await _task(db, fake_redis, principal, enq)

    def broken(**kw):
        raise RuntimeError("boom")

    llm = FakeLLM()
    llm.beta.messages.stream = broken
    assert await run_task(db, fake_redis, llm, task.id, enq) == S.RETRY
    assert enq.calls[-1] == (task.id, 30)
    assert await run_task(db, fake_redis, llm, task.id, enq) == S.FAILED
    task = await db.get(Task, task.id, populate_existing=True)
    assert task.attempts == 2 and "went wrong" in task.error


async def test_step_budget_pauses(db, fake_redis, principal):
    enq = Enq()
    task = await _task(db, fake_redis, principal, enq, budget={"max_steps": 0})
    assert await run_task(db, fake_redis, FakeLLM(), task.id, enq) == S.PAUSED
    assert (
        await db.get(Task, task.id, populate_existing=True)
    ).paused_reason == "step budget reached"


def search(i):
    return (
        [BetaToolUseBlock(type="tool_use", id=f"t{i}", name="search_memory", input={"query": "x"})],
        "tool_use",
    )


async def test_cost_budget_pauses_and_resume_grants_more(db, fake_redis, principal, monkeypatch):
    enq = Enq()
    task = await _task(db, fake_redis, principal, enq, budget={"max_cost_usd": 0.001})
    assert task.budget["max_steps"] == 25  # defaults kept next to the override
    # Each call costs $0.0008: the third call would start at $0.0016, over the $0.001 budget.
    llm = FakeLLM([search(1), search(2), done()])
    assert await run_task(db, fake_redis, llm, task.id, enq) == S.PAUSED
    task = await db.get(Task, task.id, populate_existing=True)
    assert task.paused_reason == "cost budget reached"
    assert task.usage["cost_usd"] == 0.0016 and len(llm.streams) == 2

    monkeypatch.setenv("TASK_MAX_COST_USD", "0.5")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        await TaskService(db, fake_redis, enq).resume(task.id, principal.id)
    finally:
        monkeypatch.delenv("TASK_MAX_COST_USD")
        get_settings.cache_clear()
    task = await db.get(Task, task.id, populate_existing=True)
    assert task.budget["max_cost_usd"] == 0.5  # what it used ($0.0016) plus one allowance, rounded
    assert task.budget["max_steps"] == task.usage["steps"] + 25
    assert await run_task(db, fake_redis, FakeLLM([done()]), task.id, enq) == S.COMPLETED


async def test_step_budget_resume_continues(db, fake_redis, principal):
    enq = Enq()
    task = await _task(db, fake_redis, principal, enq, budget={"max_steps": 0})
    assert await run_task(db, fake_redis, FakeLLM(), task.id, enq) == S.PAUSED
    await TaskService(db, fake_redis, enq).resume(task.id, principal.id)
    # Before: resuming re-paused at once (steps used >= max_steps never changed).
    assert await run_task(db, fake_redis, FakeLLM([done()]), task.id, enq) == S.COMPLETED


async def test_run_lock_prevents_concurrent_runners(db, fake_redis, principal):
    enq = Enq()
    task = await _task(db, fake_redis, principal, enq)
    await fake_redis.set(f"taskrun:{task.id}", "1")
    assert await run_task(db, fake_redis, FakeLLM(), task.id, enq) == "busy"


# --- devices --------------------------------------------------------------------------------
def _keypair():
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    return key, pub


async def _pair(client, login, *, tools=None):
    code = (
        await client.post("/api/v1/devices/pairing-codes", headers={"x-csrf-token": login})
    ).json()["code"]
    key, pub = _keypair()
    r = await client.post(
        "/api/v1/devices/pair",
        json={
            "code": code.lower(),
            "name": "Priya's MacBook",
            "platform": "macos",
            "kind": "desktop",
            "public_key": pub,
            "app_version": "0.1.0",
            "capabilities": {"tools": tools or []},
        },
    )
    assert r.status_code == 201, r.text
    device_id = r.json()["device_id"]
    nonce = (await client.post(f"/api/v1/devices/{device_id}/challenge")).json()["nonce"]
    sig = base64.b64encode(key.sign(auth_message(device_id, nonce))).decode()
    r = await client.post(
        f"/api/v1/devices/{device_id}/token", json={"nonce": nonce, "signature": sig}
    )
    assert r.status_code == 200
    return device_id, key, r.json()["access_token"], code


async def test_pairing_and_challenge_auth(client, login, fake_redis):
    device_id, key, token, code = await _pair(client, login)
    assert (await verify_token(fake_redis, token))["device_id"] == device_id
    # Code is single use.
    _, pub = _keypair()
    r = await client.post(
        "/api/v1/devices/pair",
        json={"code": code, "name": "x", "platform": "linux", "kind": "desktop", "public_key": pub},
    )
    assert r.status_code == 400
    # Bad signature and replayed nonce are refused.
    nonce = (await client.post(f"/api/v1/devices/{device_id}/challenge")).json()["nonce"]
    other, _ = _keypair()
    bad = base64.b64encode(other.sign(auth_message(device_id, nonce))).decode()
    assert (
        await client.post(
            f"/api/v1/devices/{device_id}/token", json={"nonce": nonce, "signature": bad}
        )
    ).status_code == 401
    good = base64.b64encode(key.sign(auth_message(device_id, nonce))).decode()
    assert (
        await client.post(
            f"/api/v1/devices/{device_id}/token", json={"nonce": nonce, "signature": good}
        )
    ).status_code == 401

    devices = (await client.get("/api/v1/devices")).json()["devices"]
    assert devices[0]["name"] == "Priya's MacBook" and devices[0]["online"] is False
    assert (
        await client.delete(f"/api/v1/devices/{device_id}", headers={"x-csrf-token": login})
    ).json() == {"status": "revoked"}
    assert await verify_token(fake_redis, token) is None
    assert (await client.post(f"/api/v1/devices/{device_id}/challenge")).status_code == 404


async def test_pairing_rejects_bad_keys_and_platforms(client, login):
    code = (
        await client.post("/api/v1/devices/pairing-codes", headers={"x-csrf-token": login})
    ).json()["code"]
    r = await client.post(
        "/api/v1/devices/pair",
        json={
            "code": code,
            "name": "x",
            "platform": "macos",
            "kind": "desktop",
            "public_key": base64.b64encode(b"x" * 40).decode(),
        },
    )
    assert r.status_code == 422
    r = await client.post(
        "/api/v1/devices/pair",
        json={
            "code": code,
            "name": "x",
            "platform": "beos",
            "kind": "desktop",
            "public_key": _keypair()[1],
        },
    )
    assert r.status_code == 422


async def test_device_tool_rpc_and_runner_bridge(db, fake_redis, principal):
    key, pub = _keypair()
    device = Device(
        principal_id=principal.id,
        name="Laptop",
        platform="linux",
        kind="desktop",
        public_key=pub,
        capabilities={
            "tools": [
                {
                    "name": "list_files",
                    "description": "List files in a granted folder",
                    "risk_level": "read",
                    "input_schema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                },
                {"name": "delete_file", "description": "Delete", "risk_level": "act"},
            ]
        },
    )
    db.add(device)
    await db.commit()
    await mark_online(fake_redis, device.id)

    async def fake_device():
        pubsub = fake_redis.pubsub()
        await pubsub.subscribe(device_channel(device.id))
        while True:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg:
                call = json.loads(msg["data"])
                await deliver_tool_result(
                    fake_redis,
                    call["call_id"],
                    {
                        "ok": True,
                        "output": {"files": ["board.pdf", "q3.xlsx"], "note": "code 482913"},
                    },
                )

    listener = asyncio.create_task(fake_device())
    await asyncio.sleep(0.05)
    try:
        assert (
            await call_device_tool(
                fake_redis, device.id, "list_files", {"path": "~/Board"}, timeout=5
            )
        )["output"]["files"][0] == "board.pdf"
        enq = Enq()
        task = await _task(
            db, fake_redis, principal, enq, goal="What is in my Board folder?", device_id=device.id
        )
        llm = FakeLLM(
            [
                (
                    [
                        BetaToolUseBlock(
                            type="tool_use",
                            id="d1",
                            name="device_list_files",
                            input={"path": "~/Board"},
                        )
                    ],
                    "tool_use",
                ),
                done("Your Board folder has board.pdf and q3.xlsx."),
            ]
        )
        assert await run_task(db, fake_redis, llm, task.id, enq) == S.COMPLETED
        tool_names = [t["name"] for t in llm.streams[0]["tools"]]
        assert (
            "device_list_files" in tool_names
            and "device_delete_file" in tool_names  # act: approval-gated (Phase 7)
        )  # act tools not bridged yet
        result = json.loads(llm.streams[1]["messages"][2]["content"][0]["content"])
        assert result["output"]["files"] == ["board.pdf", "q3.xlsx"] and "482913" not in json.dumps(
            result
        )
        assert "Laptop" in llm.creates[0]["system"][0]["text"]
    finally:
        listener.cancel()


async def test_stop_all_pauses_and_signals_devices(db, fake_redis, principal, client, login):
    enq = Enq()
    client._transport.app.dependency_overrides[get_task_enqueue] = lambda: enq
    _, pub = _keypair()
    device = Device(
        principal_id=principal.id, name="Laptop", platform="linux", kind="desktop", public_key=pub
    )
    db.add(device)
    await db.commit()
    await mark_online(fake_redis, device.id)
    task = await _task(db, fake_redis, principal, enq)
    svc = TaskService(db, fake_redis, enq)
    task = await svc.transition(task, S.PLANNING)
    task = await svc.transition(task, S.READY)
    await svc.commit()
    pubsub = fake_redis.pubsub()
    await pubsub.subscribe(device_channel(device.id))
    await pubsub.get_message(timeout=0.2)
    r = await client.post("/api/v1/tasks/stop-all", headers={"x-csrf-token": login})
    assert r.json() == {"paused": 1}
    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
    assert json.loads(msg["data"]) == {"type": "stop"}
    assert (await db.get(Task, task.id, populate_existing=True)).state == S.PAUSED


# --- WebSockets -----------------------------------------------------------------------------
@contextlib.asynccontextmanager
async def ws_app(fake_redis, enqueue):
    """WebSocket-capable client. Created inside each test (not as a fixture): the transport's
    cancel scope must be entered and exited in the same task."""
    from app.api.v1.webhooks import get_enqueue
    from app.core.redis import get_redis
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_redis] = lambda: fake_redis
    app.dependency_overrides[get_enqueue] = lambda: enqueue
    async with httpx.AsyncClient(
        transport=ASGIWebSocketTransport(app=app), base_url="http://testserver"
    ) as c:
        yield c


async def _refused(c, path, headers):
    from httpx_ws import WebSocketDisconnect, WebSocketUpgradeError

    try:
        async with aconnect_ws(path, c, headers=headers) as ws:
            await asyncio.wait_for(ws.receive_text(), 2)
    except WebSocketDisconnect as exc:
        return exc.code
    except WebSocketUpgradeError:
        return "upgrade refused"
    return None


async def test_user_websocket_receives_task_events(
    client, login, fake_redis, principal, db, enqueue
):
    cookie = f"cos_session={client.cookies.get('cos_session')}"
    async with (
        ws_app(fake_redis, enqueue) as wc,
        aconnect_ws(
            "/api/v1/ws", wc, headers={"cookie": cookie, "origin": "http://testserver"}
        ) as ws,
    ):
        for _ in range(30):  # wait until the server-side subscription is live
            if (await fake_redis.pubsub_numsub(f"events:{principal.id}"))[0][1]:
                break
            await asyncio.sleep(0.05)
        task = await _task(db, fake_redis, principal, Enq())
        seen = set()
        for _ in range(2):  # create() publishes task.event (created) + task.updated
            msg = json.loads(await asyncio.wait_for(ws.receive_text(), 3))
            seen.add(msg["type"])
            if msg["type"] == "task.updated":
                assert msg["data"]["id"] == str(task.id) and msg["data"]["state"] == "created"
        assert {"task.updated", "task.event"} <= seen


async def test_user_websocket_rejects_foreign_origin_and_no_session(
    client, login, fake_redis, enqueue
):
    cookie = f"cos_session={client.cookies.get('cos_session')}"
    async with ws_app(fake_redis, enqueue) as wc:
        assert await _refused(
            wc, "/api/v1/ws", {"cookie": cookie, "origin": "https://evil.example"}
        ) in (4403, "upgrade refused")
        assert await _refused(wc, "/api/v1/ws", {"origin": "http://testserver"}) in (
            4401,
            "upgrade refused",
        )


async def test_device_websocket_presence_rpc_and_revoke(client, login, fake_redis, enqueue):
    device_id, _, token, _ = await _pair(
        client, login, tools=[{"name": "ping", "risk_level": "read"}]
    )
    async with (
        ws_app(fake_redis, enqueue) as wc,
        aconnect_ws("/api/v1/devices/ws", wc, headers={"authorization": f"Bearer {token}"}) as ws,
    ):
        await asyncio.sleep(0.1)
        assert await is_online(fake_redis, device_id)
        await ws.send_text(json.dumps({"type": "hello", "app_version": "0.2.0"}))

        async def device_side():
            call = json.loads(await asyncio.wait_for(ws.receive_text(), 3))
            assert call["type"] == "tool_call" and call["tool"] == "ping"
            await ws.send_text(
                json.dumps(
                    {
                        "type": "tool_result",
                        "call_id": call["call_id"],
                        "ok": True,
                        "output": "pong",
                    }
                )
            )

        responder = asyncio.create_task(device_side())
        result = await call_device_tool(fake_redis, device_id, "ping", {}, timeout=5)
        await responder
        assert result == {"ok": True, "output": "pong", "error": None}

        assert (
            await client.delete(f"/api/v1/devices/{device_id}", headers={"x-csrf-token": login})
        ).status_code == 200
        msg = json.loads(await asyncio.wait_for(ws.receive_text(), 3))
        assert msg == {"type": "revoke"}
    await asyncio.sleep(0.1)
    assert not await is_online(fake_redis, device_id)
    devices = (await client.get("/api/v1/devices")).json()["devices"]
    assert devices[0]["app_version"] == "0.2.0" and devices[0]["status"] == "revoked"


async def test_device_websocket_requires_valid_token(fake_redis, enqueue):
    async with ws_app(fake_redis, enqueue) as wc:
        assert await _refused(wc, "/api/v1/devices/ws", {"authorization": "Bearer nope"}) in (
            4401,
            "upgrade refused",
        )


async def test_unknown_task_is_404(client, login):
    assert (await client.get(f"/api/v1/tasks/{uuid.uuid4()}")).status_code == 404
    assert (
        await client.post(f"/api/v1/tasks/{uuid.uuid4()}/pause", headers={"x-csrf-token": login})
    ).status_code == 404
