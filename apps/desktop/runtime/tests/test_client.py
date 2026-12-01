"""Device client against a fake cloud: HTTP via httpx.MockTransport, WebSocket via a real server."""

import asyncio
import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from websockets.asyncio.server import serve

from cos_runtime.client import PairingError, check_server_url, ws_url
from tests.conftest import server_public_b64, sign_approval

DEVICE_ID = "5f0c6a8e-1111-2222-3333-444444444444"
CODE = "ABCD-2345"


class FakeCloud:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.conn = None
        self.connected = asyncio.Event()
        self.public_key: Ed25519PublicKey | None = None
        self.pair_body: dict | None = None
        self.nonce = "nonce-0"
        self.revoked = False
        self.auth_headers: list[str] = []
        self.approval_key = server_public_b64()
        self.served_key = self.approval_key

    def handle_http(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/devices/pair":
            body = json.loads(request.content)
            if body["code"] != CODE:
                return httpx.Response(400, json={"detail": "invalid or expired pairing code"})
            self.pair_body = body
            self.public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(body["public_key"])
            )
            return httpx.Response(
                201, json={"device_id": DEVICE_ID, "approval_key": self.approval_key}
            )
        if self.revoked:
            return httpx.Response(404, json={"detail": "not found"})
        if path == f"/api/v1/devices/{DEVICE_ID}/challenge":
            self.nonce = f"nonce-{len(self.auth_headers) + 1}"
            return httpx.Response(200, json={"nonce": self.nonce})
        if path == f"/api/v1/devices/{DEVICE_ID}/token":
            body = json.loads(request.content)
            assert self.public_key is not None
            self.public_key.verify(
                base64.b64decode(body["signature"]),
                f"cos-device-auth:{DEVICE_ID}:{body['nonce']}".encode(),
            )
            return httpx.Response(200, json={"access_token": "device-token-1"})
        if path == "/api/v1/devices/approval-key":
            if request.headers.get("authorization") != "Bearer device-token-1":
                return httpx.Response(401)
            return httpx.Response(200, json={"approval_key": self.served_key})
        return httpx.Response(404)

    async def ws_handler(self, conn) -> None:
        self.auth_headers.append(conn.request.headers.get("Authorization", ""))
        if (
            conn.request.path != "/api/v1/devices/ws"
            or self.auth_headers[-1] != "Bearer device-token-1"
        ):
            await conn.close(4401, "unauthorized")
            return
        self.conn = conn
        self.connected.set()
        async for raw in conn:
            await self.inbox.put(json.loads(raw))

    async def expect(self, kind: str, timeout: float = 10) -> dict:
        while True:
            msg = await asyncio.wait_for(self.inbox.get(), timeout)
            if msg["type"] == kind:
                return msg

    async def send(self, message: dict) -> None:
        assert self.conn is not None
        await self.conn.send(json.dumps(message))


@pytest.fixture
async def cloud(rt):
    fake = FakeCloud()
    rt.client.transport = httpx.MockTransport(fake.handle_http)
    async with serve(fake.ws_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        fake.url = f"http://127.0.0.1:{port}"
        yield fake


async def paired(rt, cloud) -> None:
    device_id = await rt.client.pair(cloud.url, CODE, "CEO MacBook")
    assert device_id == DEVICE_ID
    await asyncio.wait_for(cloud.connected.wait(), 10)


def test_server_url_rules():
    assert check_server_url("https://cos.example.com/") == "https://cos.example.com"
    assert ws_url("https://cos.example.com") == "wss://cos.example.com/api/v1/devices/ws"
    assert ws_url("http://localhost:8000") == "ws://localhost:8000/api/v1/devices/ws"
    with pytest.raises(PairingError):
        check_server_url("http://cos.example.com")
    with pytest.raises(PairingError):
        check_server_url("ftp://cos.example.com")


async def test_pair_hello_and_tool_calls(rt, cloud):
    await paired(rt, cloud)
    body = cloud.pair_body
    assert (
        body["kind"] == "desktop" and body["platform"] == "linux" and body["name"] == "CEO MacBook"
    )
    assert {t["name"] for t in body["capabilities"]["tools"]} >= {
        "fs_read",
        "computer",
        "browser_submit",
    }
    assert rt.paired and rt.credentials.load_private_key() is not None

    hello = await cloud.expect("hello")
    caps = hello["capabilities"]
    assert caps["autonomy"]["fs_delete"] == "ask" and caps["unhinged"] is False
    assert caps["computer"] == {"available": True, "width": 1280, "height": 800}
    spec = next(t for t in caps["tools"] if t["name"] == "fs_delete")
    assert (
        spec["risk_level"] == "act"
        and spec["floor"] is True
        and spec["input_schema"]["type"] == "object"
    )
    assert rt.status()["connected"] is True

    await cloud.send(
        {
            "type": "tool_call",
            "call_id": "c1",
            "task_id": "t1",
            "tool": "fs_write",
            "input": {"path": "memo.md", "content": "hello"},
        }
    )
    r1 = await cloud.expect("tool_result")
    assert r1 == {
        "type": "tool_result",
        "call_id": "c1",
        "ok": True,
        "output": {
            "path": str(rt.permissions.workspace / "memo.md"),
            "bytes": 5,
            "overwritten": False,
        },
    }

    # ask_once: refused without approval, then the approved call unlocks the task.
    await cloud.send(
        {
            "type": "tool_call",
            "call_id": "c2",
            "task_id": "t1",
            "tool": "fs_move",
            "input": {"source": "memo.md", "destination": "memo2.md"},
        }
    )
    r2 = await cloud.expect("tool_result")
    assert r2["ok"] is False and "approval" in r2["error"]
    # The old unsigned `_approval_id` (or a forged `_approval`) is not an approval.
    move = {"source": "memo.md", "destination": "memo2.md"}
    for fake in ({"_approval_id": "a-1"}, {"_approval": "e30.AAAA"}):
        await cloud.send(
            {
                "type": "tool_call",
                "call_id": "c2b",
                "task_id": "t1",
                "tool": "fs_move",
                "input": {**move, **fake},
            }
        )
        assert (await cloud.expect("tool_result"))["ok"] is False
    # A token signed by another key is refused too.
    other = sign_approval("fs_move", move, device_id=DEVICE_ID, key=Ed25519PrivateKey.generate())
    await cloud.send(
        {
            "type": "tool_call",
            "call_id": "c2c",
            "task_id": "t1",
            "tool": "fs_move",
            "input": {**move, "_approval": other},
        }
    )
    r2c = await cloud.expect("tool_result")
    assert r2c["ok"] is False and "signature" in r2c["error"]
    await cloud.send(
        {
            "type": "tool_call",
            "call_id": "c3",
            "task_id": "t1",
            "tool": "fs_move",
            "input": {
                **move,
                "_approval": sign_approval("fs_move", move, device_id=DEVICE_ID, aid="a-1"),
            },
        }
    )
    assert (await cloud.expect("tool_result"))["ok"] is True
    await cloud.send(
        {
            "type": "tool_call",
            "call_id": "c4",
            "task_id": "t1",
            "tool": "fs_move",
            "input": {"source": "memo2.md", "destination": "memo3.md"},
        }
    )
    assert (await cloud.expect("tool_result"))["ok"] is True
    # The approval id never reaches the activity log or the tool.
    assert all("a-1" not in row["summary"] for row in rt.activity.recent(20))

    # Settings change → a fresh hello.
    await rt.update_settings(unhinged=True)
    assert (await cloud.expect("hello"))["capabilities"]["unhinged"] is True

    # Concurrent calls each get their own result.
    for i in range(3):
        await cloud.send(
            {
                "type": "tool_call",
                "call_id": f"p{i}",
                "task_id": "t2",
                "tool": "fs_list",
                "input": {},
            }
        )
    ids = {(await cloud.expect("tool_result"))["call_id"] for _ in range(3)}
    assert ids == {"p0", "p1", "p2"}


async def test_stop_and_local_kill_switch(rt, cloud):
    await paired(rt, cloud)
    await cloud.expect("hello")
    await cloud.send({"type": "stop", "task_id": None})
    for _ in range(50):
        if rt.halted:
            break
        await asyncio.sleep(0.02)
    assert rt.halted
    await cloud.send(
        {"type": "tool_call", "call_id": "c1", "task_id": "t1", "tool": "fs_list", "input": {}}
    )
    r = await cloud.expect("tool_result")
    assert r["ok"] is False and "halted" in r["error"]
    rt.resume()
    await rt.local_stop()
    assert (await cloud.expect("stop_all"))["type"] == "stop_all"


async def test_revoke_wipes_credentials(rt, cloud):
    await paired(rt, cloud)
    await cloud.expect("hello")
    cloud.revoked = True
    await cloud.send({"type": "revoke"})
    for _ in range(100):
        if not rt.paired:
            break
        await asyncio.sleep(0.02)
    assert not rt.paired
    assert rt.credentials.load_private_key() is None
    assert rt.activity.recent(1)[0]["tool"] == "revoke"


async def test_close_4403_means_revoked(rt, cloud):
    await paired(rt, cloud)
    await cloud.expect("hello")
    await cloud.conn.close(4403, "device revoked")
    for _ in range(100):
        if not rt.paired:
            break
        await asyncio.sleep(0.02)
    assert not rt.paired


async def test_bad_pairing_code(rt, cloud):
    with pytest.raises(PairingError, match="400"):
        await rt.client.pair(cloud.url, "WRONG-CODE", "x")
    assert not rt.paired


async def test_approval_key_pinned_on_first_use_and_never_replaced(rt, cloud, caplog):
    from tests.conftest import server_public_b64

    cloud.approval_key = None  # an older server: no key in the pairing answer
    await paired(rt, cloud)
    await cloud.expect("hello")
    assert rt.approvals.pinned_key() == cloud.served_key  # fetched with the device token

    # A different key served later is refused and logged; the pinned key stays.
    cloud.served_key = server_public_b64(Ed25519PrivateKey.generate())
    await rt.client.ensure_approval_key()
    assert rt.approvals.pinned_key() != cloud.served_key
    assert "DIFFERENT approval-signing key" in caplog.text
