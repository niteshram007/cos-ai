from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from PIL import Image


class FakeScreen:
    """A HiDPI screen: physical pixels are 2x the logical (input) coordinate space."""

    def __init__(
        self, physical: tuple[int, int] = (2560, 1600), logical: tuple[int, int] = (1280, 800)
    ) -> None:
        self.physical = physical
        self.logical = logical

    def physical_size(self) -> tuple[int, int]:
        return self.physical

    def logical_size(self) -> tuple[int, int]:
        return self.logical

    def capture(self) -> Any:
        return Image.new("RGB", self.physical, (30, 60, 90))


class FakeInput:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.pos = (0, 0)
        self.down_keys: set[str] = set()
        self.down_buttons: set[str] = set()

    def move(self, x: int, y: int) -> None:
        self.pos = (x, y)
        self.calls.append(("move", x, y))

    def position(self) -> tuple[int, int]:
        return self.pos

    def press(self, button: str) -> None:
        self.down_buttons.add(button)
        self.calls.append(("press", button))

    def release(self, button: str) -> None:
        self.down_buttons.discard(button)
        self.calls.append(("release", button))

    def click(self, button: str, count: int) -> None:
        self.calls.append(("click", button, count))

    def scroll(self, dx: int, dy: int) -> None:
        self.calls.append(("scroll", dx, dy))

    def key_down(self, key: str) -> None:
        self.down_keys.add(key)
        self.calls.append(("key_down", key))

    def key_up(self, key: str) -> None:
        self.down_keys.discard(key)
        self.calls.append(("key_up", key))

    def type_text(self, text: str) -> None:
        self.calls.append(("type", text))


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    data = tmp_path / "data"
    workspace = tmp_path / "workspace"
    data.mkdir()
    monkeypatch.setenv("COS_DATA_DIR", str(data))
    monkeypatch.setenv("COS_WORKSPACE", str(workspace))
    monkeypatch.setenv("COS_CREDENTIAL_BACKEND", "file")
    monkeypatch.setenv("COS_BROWSER_HEADLESS", "1")
    return {"data": data, "workspace": workspace, "tmp": tmp_path}


@pytest.fixture
def fake_input() -> FakeInput:
    return FakeInput()


@pytest.fixture
async def rt(env: dict[str, Path], fake_input: FakeInput):
    from cos_runtime.runtime import Runtime
    from cos_runtime.tools.computer import ComputerExecutor

    runtime = Runtime(env["data"], executor=ComputerExecutor(FakeScreen(), fake_input))
    yield runtime
    await runtime.aclose()


# --- signed approvals (what the server attaches to an approved device call) -----------------
SERVER_KEY = Ed25519PrivateKey.generate()
TEST_DEVICE_ID = "5f0c6a8e-0000-4000-8000-00000000d0d0"


def server_public_b64(key: Ed25519PrivateKey = SERVER_KEY) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_approval(
    tool: str,
    data: dict[str, Any],
    *,
    device_id: str = TEST_DEVICE_ID,
    aid: str | None = None,
    exp: float | None = None,
    key: Ed25519PrivateKey = SERVER_KEY,
) -> str:
    clean = {k: v for k, v in data.items() if not k.startswith("_")}
    canonical = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    payload = {
        "v": 1,
        "aid": aid or str(uuid.uuid4()),
        "dev": device_id,
        "tool": tool,
        "in": digest,
        "iat": int(time.time()),
        "exp": int(exp if exp is not None else time.time() + 300),
        "n": secrets.token_urlsafe(12),
    }
    body = _b64u(json.dumps(payload, separators=(",", ":")).encode())
    return body + "." + _b64u(key.sign(body.encode()))


def trust_test_server(rt: Any) -> None:
    """Pair-like state for approval tests: a device id and the test server key pinned."""
    if not rt.store.settings.device_id:
        rt.store.settings.device_id = TEST_DEVICE_ID
    rt.approvals.pin(server_public_b64())


def approve(rt: Any, tool: str, data: dict[str, Any], **kw: Any) -> dict[str, Any]:
    """`data` plus a valid signed approval for this runtime."""
    trust_test_server(rt)
    return {
        **data,
        "_approval": sign_approval(tool, data, device_id=rt.store.settings.device_id, **kw),
    }
