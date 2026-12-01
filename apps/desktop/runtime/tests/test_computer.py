import asyncio
import base64
import io

import pytest
from PIL import Image

from cos_runtime.tools.base import ToolError
from cos_runtime.tools.computer import (
    API_MAX_VISUAL_TOKENS,
    MEMBERS,
    ComputerExecutor,
    parse_combo,
    scaled_size,
    visual_tokens,
)
from tests.conftest import FakeInput, FakeScreen, approve


def _png_size(result):
    assert result["image"]["media_type"] == "image/png"
    return Image.open(io.BytesIO(base64.b64decode(result["image"]["data"]))).size


def test_scaled_size_math():
    assert scaled_size(1280, 800) == (1280, 800)
    assert scaled_size(2560, 1600) == (1280, 800)
    assert scaled_size(2880, 1800) == (1280, 800)
    assert scaled_size(3840, 2160) == (1280, 720)
    assert scaled_size(1024, 768) == (1024, 768)  # never upscale
    w, h = scaled_size(10000, 10000, max_long_edge=2576)
    assert max(w, h) <= 2576 and visual_tokens(w, h) <= API_MAX_VISUAL_TOKENS
    assert len(MEMBERS) == 17


def test_key_parsing():
    assert parse_combo("cmd+Shift+s") == ["super", "shift", "s"]
    assert parse_combo("Return") == ["enter"]
    with pytest.raises(ToolError):
        parse_combo("hyper+q")


@pytest.fixture
def ex():
    # Retina-style: 2880x1800 physical, 1440x900 logical points → 1280x800 screenshots.
    return ComputerExecutor(FakeScreen((2880, 1800), (1440, 900)), FakeInput())


async def test_screenshot_zoom_and_mapping(ex):
    abort = asyncio.Event()
    assert ex.screenshot_size() == (1280, 800)
    assert _png_size(await ex.run("screenshot", {}, abort)) == (1280, 800)
    assert _png_size(await ex.run("zoom", {"region": [0, 0, 640, 400]}, abort)) == (1280, 800)
    with pytest.raises(ToolError):
        await ex.run("zoom", {"region": [10, 10, 5, 5]}, abort)
    await ex.run("left_click", {"coordinate": [640, 400]}, abort)
    assert ex.inputs.calls[-2:] == [("move", 720, 450), ("click", "left", 1)]
    ex.inputs.pos = (720, 450)
    assert await ex.run("cursor_position", {}, abort) == {"text": "X=640, Y=400"}
    with pytest.raises(ToolError, match="outside"):
        await ex.run("mouse_move", {"coordinate": [1280, 10]}, abort)
    with pytest.raises(ToolError):
        await ex.run("format_c", {}, abort)


async def test_modifiers_are_released(ex):
    abort = asyncio.Event()
    await ex.run("triple_click", {"coordinate": [10, 10], "text": "shift+ctrl"}, abort)
    calls = ex.inputs.calls
    assert calls[0] == ("key_down", "shift") and calls[1] == ("key_down", "ctrl")
    assert ("click", "left", 3) in calls
    assert calls[-2:] == [("key_up", "ctrl"), ("key_up", "shift")]
    assert ex.inputs.down_keys == set()
    await ex.run("key", {"text": "ctrl+s", "repeat": 2}, abort)
    assert ex.inputs.calls.count(("key_down", "s")) == 2 and ex.inputs.down_keys == set()
    await ex.run(
        "scroll", {"scroll_direction": "down", "scroll_amount": 5, "coordinate": [100, 100]}, abort
    )
    assert ex.inputs.calls[-1] == ("scroll", 0, -5)
    await ex.run("left_click_drag", {"start_coordinate": [0, 0], "coordinate": [100, 100]}, abort)
    assert ex.inputs.down_buttons == set()
    await ex.run("type", {"text": "x" * 120}, abort)
    assert [c for c in ex.inputs.calls if c[0] == "type"] == [
        ("type", "x" * 50),
        ("type", "x" * 50),
        ("type", "x" * 20),
    ]


async def test_stop_releases_held_keys_and_buttons(ex):
    abort = asyncio.Event()
    await ex.run("left_mouse_down", {}, abort)
    assert ex.inputs.down_buttons == {"left"}
    hold = asyncio.create_task(ex.run("hold_key", {"text": "shift", "duration": 30}, abort))
    await asyncio.sleep(0.05)
    assert "shift" in ex.inputs.down_keys and ex.active
    abort.set()
    ex.release_all()
    with pytest.raises(ToolError, match="stopped"):
        await hold
    assert ex.inputs.down_keys == set() and ex.inputs.down_buttons == set()
    with pytest.raises(ToolError, match="stopped"):
        await ex.run("wait", {"duration": 1}, abort)


async def test_computer_tool_through_runtime(rt, fake_input):
    caps = rt.capabilities()
    assert caps["computer"] == {"available": True, "width": 1280, "height": 800}
    assert any(t["name"] == "computer" and t["risk_level"] == "act" for t in caps["tools"])
    with pytest.raises(ToolError):
        await rt.execute("computer", {"member": "screenshot"}, "t1")  # ask_once needs approval
    shot = await rt.execute("computer", approve(rt, "computer", {"member": "screenshot"}), "t1")
    assert "image" in shot
    assert rt.status()["computer_control_active"] is True
    assert rt.activity.recent(1)[0]["thumbnail"] is not None
    await rt.execute("computer", {"member": "left_click", "coordinate": [5, 5]}, "t1")
    assert fake_input.calls[-1] == ("click", "left", 1)


async def test_computer_not_advertised_without_display(env):
    from cos_runtime.runtime import Runtime

    runtime = Runtime(env["data"], executor=None)
    try:
        caps = runtime.capabilities()
        assert caps["computer"]["available"] is False
        assert all(t["name"] != "computer" for t in caps["tools"])
    finally:
        await runtime.aclose()
