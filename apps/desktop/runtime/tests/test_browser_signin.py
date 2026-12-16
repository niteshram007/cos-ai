"""Sign in with Microsoft from the desktop app: the one-shot loopback listener."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from cos_runtime import browser_signin
from cos_runtime.api import create_app
from cos_runtime.browser_signin import BrowserSignIn
from cos_runtime.client import PairingError

SERVER = "https://cos.example.com"
SECRET = "s3cret-for-tests-0123456789"


def _attempt(url: str) -> tuple[int, str]:
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{SERVER}/api/v1/auth/login"
    nxt = urlsplit(parse_qs(parts.query)["next"][0])
    assert nxt.path == "/link-desktop"
    q = parse_qs(nxt.query)
    return int(q["port"][0]), q["state"][0]


class FakePair:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.error = error

    async def __call__(self, server_url: str, code: str, device_name: str) -> str:
        self.calls.append((server_url, code, device_name))
        if self.error:
            raise self.error
        return "device-1"


async def _get(port: int, path: str, host: str | None = None) -> httpx.Response:
    async with httpx.AsyncClient() as client:
        headers = {"Host": host} if host else {}
        return await client.get(f"http://127.0.0.1:{port}{path}", headers=headers)


async def test_valid_callback_pairs_once_and_closes():
    pair = FakePair()
    signin = BrowserSignIn(pair)
    port, state = _attempt(await signin.start(SERVER + "/", "Work laptop"))
    assert signin.status() == {"state": "waiting"}

    r = await _get(port, f"/callback?state={state}&code=abcd-2345")
    assert r.status_code == 200 and "signed in" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert pair.calls == [(SERVER, "ABCD-2345", "Work laptop")]
    assert signin.status() == {"state": "paired", "device_id": "device-1"}

    await asyncio.sleep(0.1)
    with pytest.raises(httpx.ConnectError):  # one-shot: the listener is gone
        await _get(port, f"/callback?state={state}&code=ABCD-2345")
    assert len(pair.calls) == 1


async def test_rejects_wrong_state_host_and_path_without_ending_the_attempt():
    pair = FakePair()
    signin = BrowserSignIn(pair)
    port, state = _attempt(await signin.start(SERVER, "Mac"))

    r = await _get(port, "/callback?state=someone-elses&code=ABCD-2345")
    assert r.status_code == 400 and "expired" in r.text
    r = await _get(port, "/callback?code=ABCD-2345")
    assert r.status_code == 400
    r = await _get(port, f"/callback?state={state}&code=ABCD-2345", host="evil.example")
    assert r.status_code == 403
    r = await _get(port, "/favicon.ico")
    assert r.status_code == 404
    assert pair.calls == [] and signin.status() == {"state": "waiting"}

    r = await _get(port, f"/callback?state={state}&code=ABCD-2345", host=f"localhost:{port}")
    assert r.status_code == 200 and pair.calls == [(SERVER, "ABCD-2345", "Mac")]


@pytest.mark.parametrize(
    ("query", "error", "message"),
    [
        ("code=ABCD-2345", PairingError("pairing code expired"), "pairing code expired"),
        ("code=ABCD-2345", OSError("connection refused"), "Couldn't reach the server"),
        ("error=You+cancelled", None, "You cancelled"),
        ("code=<script>", None, "didn't send a pairing code"),
    ],
)
async def test_failures_are_reported_to_the_app_and_the_browser(query, error, message):
    signin = BrowserSignIn(FakePair(error))
    port, state = _attempt(await signin.start(SERVER, "Mac"))
    r = await _get(port, f"/callback?state={state}&{query}")
    assert r.status_code == 400 and "<script>" not in r.text
    status = signin.status()
    assert status["state"] == "failed" and message in status["message"]


async def test_cancel_and_restart_and_timeout(monkeypatch):
    pair = FakePair()
    signin = BrowserSignIn(pair)
    port, state = _attempt(await signin.start(SERVER, "Mac"))
    await signin.cancel()
    assert signin.status() == {"state": "idle"}
    with pytest.raises(httpx.ConnectError):
        await _get(port, f"/callback?state={state}&code=ABCD-2345")

    # A new attempt replaces the old one: the old state no longer works.
    port1, state1 = _attempt(await signin.start(SERVER, "Mac"))
    port2, state2 = _attempt(await signin.start(SERVER, "Mac"))
    assert state1 != state2
    with pytest.raises(httpx.ConnectError):
        await _get(port1, f"/callback?state={state1}&code=ABCD-2345")
    await signin.cancel()

    monkeypatch.setattr(browser_signin, "TIMEOUT_SECONDS", 0.05)
    port, state = _attempt(await signin.start(SERVER, "Mac"))
    await asyncio.sleep(0.2)
    assert signin.status()["state"] == "failed" and "timed out" in signin.status()["message"]
    with pytest.raises(httpx.ConnectError):
        await _get(port, f"/callback?state={state}&code=ABCD-2345")
    assert pair.calls == []


@pytest.fixture
async def api(rt):
    transport = httpx.ASGITransport(app=create_app(rt, SECRET))
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:5555",
        headers={"Authorization": f"Bearer {SECRET}"},
    ) as client:
        yield client


async def test_runtime_api_routes(api):
    body = {"server_url": SERVER, "device_name": "Mac"}
    assert (
        await api.post("/pair-browser", json=body, headers={"Authorization": ""})
    ).status_code == 401
    r = await api.post("/pair-browser", json={**body, "server_url": "http://cos.example.com"})
    assert r.status_code == 400
    r = await api.post("/pair-browser", json=body)
    assert r.status_code == 200
    port, _ = _attempt(r.json()["url"])
    assert (await api.get("/pair-browser")).json() == {"state": "waiting"}
    assert (await api.post("/pair-browser/cancel")).json() == {"state": "idle"}
    with pytest.raises(httpx.ConnectError):
        await _get(port, "/callback")
