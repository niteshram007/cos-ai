"""Password sign-in (pairing), the workspace session handoff and document_fetch, against a fake
server (httpx.MockTransport)."""

import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from cos_runtime.api import create_app
from cos_runtime.permissions import Refused
from cos_runtime.tools.base import ToolError

SECRET = "s3cret-for-tests-0123456789"
SERVER = "https://cos.example.com"
DEVICE_ID = "5f0c6a8e-1111-2222-3333-444444444444"
EMAIL = "ceo@example.com"
PASSWORD = "correct horse battery staple"
DOC_ID = "9b2d1c3e-aaaa-bbbb-cccc-000000000001"


class FakeServer:
    def __init__(self) -> None:
        self.public_key: Ed25519PublicKey | None = None
        self.pair_body: dict | None = None
        self.pair_status: int | None = None  # force an error status for pair-password
        self.tokens_issued = 0
        self.valid_tokens: set[str] = set()
        self.handoff_status = 200
        self.handoff_url = f"{SERVER}/api/v1/auth/desktop?code=one-time-1"
        self.handoff_auth: list[str] = []
        self.documents: dict[str, tuple[bytes, dict[str, str]]] = {}
        self.revoked = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if path == "/api/v1/devices/pair-password":
            body = json.loads(request.content)
            if self.pair_status:
                return httpx.Response(self.pair_status, json={"detail": "nope"})
            if body["email"] != EMAIL or body["password"] != PASSWORD:
                return httpx.Response(401, json={"detail": "invalid email or password"})
            self.pair_body = body
            self.public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(body["public_key"])
            )
            return httpx.Response(201, json={"device_id": DEVICE_ID})
        if self.revoked:
            return httpx.Response(404, json={"detail": "not found"})
        if path == f"/api/v1/devices/{DEVICE_ID}/challenge":
            return httpx.Response(200, json={"nonce": f"nonce-{self.tokens_issued}"})
        if path == f"/api/v1/devices/{DEVICE_ID}/token":
            body = json.loads(request.content)
            assert self.public_key is not None
            self.public_key.verify(
                base64.b64decode(body["signature"]),
                f"cos-device-auth:{DEVICE_ID}:{body['nonce']}".encode(),
            )
            self.tokens_issued += 1
            token = f"device-token-{self.tokens_issued}"
            self.valid_tokens.add(token)
            return httpx.Response(200, json={"access_token": token, "expires_in": 900})
        token = auth[7:] if auth.startswith("Bearer ") else ""
        if path == f"/api/v1/devices/{DEVICE_ID}/session-handoff":
            assert request.method == "POST"
            self.handoff_auth.append(token)
            if token not in self.valid_tokens:
                return httpx.Response(401, json={"detail": "invalid token"})
            if self.handoff_status != 200:
                return httpx.Response(self.handoff_status, json={"detail": "no"})
            return httpx.Response(200, json={"url": self.handoff_url, "expires_in": 60})
        if path.startswith("/api/v1/devices/documents/"):
            if token not in self.valid_tokens:
                return httpx.Response(401, json={"detail": "invalid token"})
            doc = self.documents.get(path.rsplit("/", 1)[1])
            if doc is None:
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(200, content=doc[0], headers=doc[1])
        return httpx.Response(404)


@pytest.fixture
def server(rt, monkeypatch):
    fake = FakeServer()
    rt.client.transport = httpx.MockTransport(fake)
    # No device WebSocket in these tests: only the HTTP calls are under test.
    monkeypatch.setattr(rt.client, "start", lambda: None)
    return fake


@pytest.fixture
async def api(rt):
    transport = httpx.ASGITransport(app=create_app(rt, SECRET))
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:5555",
        headers={"Authorization": f"Bearer {SECRET}"},
    ) as client:
        yield client


def signin(**overrides):
    return {
        "server_url": SERVER + "/",
        "email": EMAIL,
        "password": PASSWORD,
        "device_name": "CEO MacBook",
        **overrides,
    }


async def test_password_signin_pairs_and_never_stores_the_password(api, rt, server, env):
    r = await api.post("/pair-password", json=signin())
    assert r.status_code == 200 and r.json() == {"device_id": DEVICE_ID}
    body = server.pair_body
    assert body is not None
    assert body["email"] == EMAIL and body["password"] == PASSWORD
    assert body["kind"] == "desktop" and body["name"] == "CEO MacBook"
    assert body["platform"] == "linux" and "code" not in body
    assert "document_fetch" in {t["name"] for t in body["capabilities"]["tools"]}
    assert len(base64.b64decode(body["public_key"])) == 32

    status = (await api.get("/status")).json()
    assert status["paired"] is True and status["server_url"] == SERVER
    assert status["device_id"] == DEVICE_ID
    assert rt.credentials.load_private_key() is not None

    # The password is nowhere on disk and not in the activity log.
    for path in env["data"].rglob("*"):
        if path.is_file():
            assert PASSWORD.encode() not in path.read_bytes(), path
    assert all(PASSWORD not in row["summary"] for row in rt.activity.recent(50))

    again = await api.post("/pair-password", json=signin())
    assert again.status_code == 409


@pytest.mark.parametrize(
    ("server_status", "reason", "text"),
    [
        (401, "wrong_password", "Wrong email or password"),
        (403, "suspended", "suspended"),
        (404, "password_disabled", "pairing code"),
        (429, "rate_limited", "15 minutes"),
        (500, "error", "500"),
    ],
)
async def test_password_signin_errors(api, rt, server, server_status, reason, text):
    server.pair_status = server_status
    r = await api.post("/pair-password", json=signin())
    assert r.status_code == 400
    assert r.json()["reason"] == reason and text in r.json()["detail"]
    assert PASSWORD not in r.text
    assert not rt.paired and rt.credentials.load_private_key() is None


async def test_password_signin_validation(api, rt, server):
    r = await api.post("/pair-password", json=signin(server_url="http://evil.example"))
    assert r.status_code == 400 and "plain http" in r.json()["detail"]
    # Validation errors never echo the submitted values back.
    r = await api.post("/pair-password", json=signin(password="x" * 2000))
    assert r.status_code == 422 and "password" in r.json()["detail"]
    assert "xxxx" not in r.text
    r = await api.post("/pair-password", json=signin(email="ceo@example.com", password=""))
    assert r.status_code == 422 and server.pair_body is None


async def test_workspace_link(api, rt, server):
    r = await api.post("/workspace-link")
    assert r.status_code == 409 and "not signed in" in r.json()["detail"]

    assert (await api.post("/pair-password", json=signin())).status_code == 200
    r = await api.post("/workspace-link")
    assert r.status_code == 200
    assert r.json() == {
        "url": f"{SERVER}/api/v1/auth/desktop?code=one-time-1",
        "server_url": SERVER,
    }
    assert server.handoff_auth == ["device-token-1"]

    # The cached token is reused.
    assert (await api.post("/workspace-link")).status_code == 200
    assert server.tokens_issued == 1

    # Expired token → re-authenticate and retry once.
    server.valid_tokens.clear()
    r = await api.post("/workspace-link")
    assert r.status_code == 200 and server.tokens_issued == 2
    assert server.handoff_auth[-2:] == ["device-token-1", "device-token-2"]

    # A link on another host name is pinned to the server origin we signed in to.
    server.handoff_url = "https://cos.internal:8443/api/v1/auth/desktop?code=abc"
    assert (await api.post("/workspace-link")).json()["url"] == (
        f"{SERVER}/api/v1/auth/desktop?code=abc"
    )
    server.handoff_url = "/api/v1/auth/desktop?code=rel"
    assert (await api.post("/workspace-link")).json()["url"] == (
        f"{SERVER}/api/v1/auth/desktop?code=rel"
    )

    server.handoff_status = 404
    r = await api.post("/workspace-link")
    assert r.status_code == 502 and "update the server" in r.json()["detail"]

    # Revoked device → 403, and the pairing is forgotten.
    server.handoff_status = 403
    r = await api.post("/workspace-link")
    assert r.status_code == 403 and "Sign in again" in r.json()["detail"]
    assert not rt.paired and rt.credentials.load_private_key() is None


async def test_workspace_link_unknown_device(api, rt, server):
    assert (await api.post("/pair-password", json=signin())).status_code == 200
    server.revoked = True
    r = await api.post("/workspace-link")
    assert r.status_code == 403 and not rt.paired


async def test_workspace_link_unreachable(api, rt, server):
    assert (await api.post("/pair-password", json=signin())).status_code == 200

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    rt.client.transport = httpx.MockTransport(down)
    rt.client.forget_token()
    r = await api.post("/workspace-link")
    assert r.status_code == 502 and "reach the server" in r.json()["detail"]
    assert rt.paired


async def test_document_fetch(api, rt, server, env, tmp_path):
    tools = {t["name"]: t for t in (await api.get("/tools")).json()}
    spec = tools["document_fetch"]
    assert spec["risk_level"] == "draft" and spec["floor"] is False
    assert spec["autonomy"] == "auto" and spec["input_schema"]["required"] == ["document_id"]

    with pytest.raises(ToolError, match="not paired"):
        await rt.execute("document_fetch", {"document_id": DOC_ID}, "t1")

    assert (await api.post("/pair-password", json=signin())).status_code == 200
    server.documents[DOC_ID] = (
        b"%PDF-1.4 board pack",
        {
            "content-type": "application/pdf",
            "content-disposition": 'attachment; filename="Board pack Q3.pdf"',
        },
    )
    r1 = await rt.execute("document_fetch", {"document_id": DOC_ID}, "t1")
    workspace = rt.permissions.workspace
    assert r1 == {"path": str(workspace / "Board pack Q3.pdf"), "bytes": 19}
    assert (workspace / "Board pack Q3.pdf").read_bytes() == b"%PDF-1.4 board pack"

    # Never overwrites.
    r2 = await rt.execute("document_fetch", {"document_id": DOC_ID, "folder": None}, "t1")
    assert r2["path"] == str(workspace / "Board pack Q3 (1).pdf")
    assert (workspace / "Board pack Q3.pdf").read_bytes() == b"%PDF-1.4 board pack"

    # Into a granted folder (relative paths are inside the workspace; created if missing).
    r3 = await rt.execute("document_fetch", {"document_id": DOC_ID, "folder": "Board/Q3"}, "t1")
    assert r3["path"] == str(workspace / "Board" / "Q3" / "Board pack Q3.pdf")
    extra = tmp_path / "Finance"
    extra.mkdir()
    await rt.update_settings(granted_folders=[str(extra)])
    r4 = await rt.execute("document_fetch", {"document_id": DOC_ID, "folder": str(extra)}, "t1")
    assert r4["path"] == str(extra.resolve() / "Board pack Q3.pdf")

    # Outside the granted folders → refused before anything is downloaded.
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    with pytest.raises(Refused):
        await rt.execute("document_fetch", {"document_id": DOC_ID, "folder": str(outside)}, "t1")
    assert list(outside.iterdir()) == []

    # Hostile file names stay inside the folder; RFC 5987 names are decoded.
    server.documents["00000000-0000-4000-8000-00000000e011"] = (
        b"x",
        {"content-disposition": 'attachment; filename="../../etc/passwd"'},
    )
    r5 = await rt.execute(
        "document_fetch", {"document_id": "00000000-0000-4000-8000-00000000e011"}, "t1"
    )
    assert r5["path"] == str(workspace / "passwd")
    server.documents["00000000-0000-4000-8000-0000000000f8"] = (
        b"y",
        {"content-disposition": "attachment; filename*=UTF-8''Re%CC%81sume%CC%81.docx"},
    )
    r6 = await rt.execute(
        "document_fetch", {"document_id": "00000000-0000-4000-8000-0000000000f8"}, "t1"
    )
    assert r6["path"].startswith(str(workspace)) and r6["path"].endswith(".docx")
    server.documents["00000000-0000-4000-8000-0000000000f9"] = (
        b"q",
        {"content-disposition": "attachment; filename*=utf-8''Q3%20plan.docx"},
    )
    r6b = await rt.execute(
        "document_fetch", {"document_id": "00000000-0000-4000-8000-0000000000f9"}, "t1"
    )
    assert r6b["path"] == str(workspace / "Q3 plan.docx")
    server.documents["00000000-0000-4000-8000-0000000000fa"] = (
        b"w",
        {"content-disposition": "attachment; filename*=utf-8''..%2F..%2Fsecret%5Cevil.txt"},
    )
    r6c = await rt.execute(
        "document_fetch", {"document_id": "00000000-0000-4000-8000-0000000000fa"}, "t1"
    )
    assert r6c["path"] == str(workspace / "evil.txt")
    with pytest.raises(ToolError, match="UUID"):
        await rt.execute("document_fetch", {"document_id": "not-a-uuid"}, "t1")
    server.documents["abcdef12-0000-4000-8000-000000000000"] = (
        b"z",
        {"content-type": "application/pdf"},
    )
    r7 = await rt.execute(
        "document_fetch", {"document_id": "abcdef12-0000-4000-8000-000000000000"}, "t1"
    )
    assert r7["path"] == str(workspace / "document-abcdef12.pdf")

    with pytest.raises(ToolError, match="not found"):
        await rt.execute(
            "document_fetch", {"document_id": "00000000-0000-4000-8000-00000000dead"}, "t1"
        )
    with pytest.raises(ToolError, match="UUID"):
        await rt.execute("document_fetch", {"document_id": "../admin"}, "t1")

    # Expired token → refreshed transparently.
    server.valid_tokens.clear()
    issued = server.tokens_issued
    await rt.execute("document_fetch", {"document_id": DOC_ID}, "t2")
    assert server.tokens_issued == issued + 1

    rows = rt.activity.recent(30)
    assert any(r["tool"] == "document_fetch" and r["ok"] for r in rows)


def test_notify_messages_become_one_stdout_line(capsys):
    from cos_runtime.client import NOTIFY_PREFIX, announce

    announce(
        {
            "type": "notify",
            "title": "Task done: Launch plan",
            "body": "24 items",
            "link": "/app",
            "id": "x",
            "evil": "<script>",
        }
    )
    announce({"type": "notify", "title": ""})  # nothing to show
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and out[0].startswith(NOTIFY_PREFIX)
    import json

    data = json.loads(out[0][len(NOTIFY_PREFIX) :])
    assert data == {"title": "Task done: Launch plan", "body": "24 items", "link": "/app"}
