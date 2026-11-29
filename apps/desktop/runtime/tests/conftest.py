from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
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


APPROVED = {"_approval_id": "11111111-2222-3333-4444-555555555555"}
