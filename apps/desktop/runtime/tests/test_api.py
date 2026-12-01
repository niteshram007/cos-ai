import httpx
import pytest

from cos_runtime.api import create_app
from tests.conftest import approve

SECRET = "s3cret-for-tests-0123456789"


@pytest.fixture
async def api(rt):
    transport = httpx.ASGITransport(app=create_app(rt, SECRET))
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:5555",
        headers={"Authorization": f"Bearer {SECRET}"},
    ) as client:
        yield client


async def test_auth_and_host_guard(api):
    assert (await api.get("/status")).status_code == 200
    assert (await api.get("/status", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await api.get("/status", headers={"Authorization": ""})).status_code == 401
    r = await api.get("/status", headers={"Host": "evil.example"})
    assert r.status_code == 403 and r.json()["detail"] == "forbidden host"
    assert (await api.get("/status", headers={"Host": "localhost:5555"})).status_code == 200
    assert (await api.get("/docs")).status_code == 404


async def test_status_tools_settings(api, env, tmp_path):
    status = (await api.get("/status")).json()
    assert status["paired"] is False and status["halted"] is False and status["platform"] == "linux"
    tools = (await api.get("/tools")).json()
    by_name = {t["name"]: t for t in tools}
    assert by_name["fs_delete"]["floor"] is True and by_name["fs_delete"]["autonomy"] == "ask"
    assert by_name["fs_read"]["autonomy"] == "auto"

    extra = tmp_path / "Board"
    extra.mkdir()
    r = await api.put(
        "/settings",
        json={
            "granted_folders": [str(extra)],
            "autonomy": {"fs_delete": "auto", "fs_move": "auto"},
            "unhinged": True,
        },
    )
    body = r.json()
    assert r.status_code == 200
    assert body["autonomy"]["fs_delete"] == "ask" and body["autonomy"]["fs_move"] == "auto"
    assert body["granted_folders"] == [str(env["workspace"].resolve()), str(extra.resolve())]
    assert body["unhinged"] is True
    assert (
        await api.put("/settings", json={"granted_folders": ["/no/such/dir"]})
    ).status_code == 422
    assert (await api.put("/settings", json={"autonomy": {"fs_move": "maybe"}})).status_code == 422
    assert (await api.get("/settings")).json() == body


async def test_stop_resume_activity_thumbnail(api, rt):
    await rt.execute("computer", approve(rt, "computer", {"member": "screenshot"}), "t1")
    rows = (await api.get("/activity?limit=5")).json()
    assert rows[0]["tool"] == "computer" and rows[0]["thumbnail"]
    thumb = await api.get(rows[0]["thumbnail"])
    assert thumb.status_code == 200 and thumb.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert (await api.get("/activity/thumbnail/999999")).status_code == 404

    assert (await api.post("/stop")).json()["halted"] is True
    assert (await api.get("/activity?limit=1")).json()[0]["tool"] == "stop"
    assert (await api.post("/resume")).json()["halted"] is False


async def test_pair_errors(api, rt):
    rt.client.transport = httpx.MockTransport(
        lambda req: httpx.Response(400, json={"detail": "expired code"})
    )
    r = await api.post(
        "/pair",
        json={"server_url": "http://localhost:9", "code": "ABCD-2345", "device_name": "Mac"},
    )
    assert r.status_code == 400 and "expired code" in r.json()["detail"]
    r = await api.post(
        "/pair",
        json={"server_url": "http://evil.example", "code": "ABCD-2345", "device_name": "Mac"},
    )
    assert r.status_code == 400
    assert (await api.post("/unpair")).json() == {"paired": False}
