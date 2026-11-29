"""Executor for Claude's computer-use toolset (`computer_toolset_20260801`).

The cloud agent receives Claude's member calls (screenshot, left_click, type, …) and forwards each
as a `computer` device tool call: {"member": <name>, ...member params}. This module runs them on
the real screen, mouse and keyboard.

Coordinates: Claude works in the pixel space of the screenshots we return. Screenshots are
captured at physical resolution, downscaled (long edge ≤ 1280 px, ≤ 4784 visual tokens) and
Claude's coordinates are mapped back to the OS input coordinate space (logical points, which
handles HiDPI/Retina) before acting.
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
import time
from collections.abc import Callable
from typing import Any, Protocol

from cos_runtime.tools.base import Tool, ToolContext, ToolError

MAX_LONG_EDGE = 1280
API_MAX_LONG_EDGE = 2576
API_MAX_VISUAL_TOKENS = 4784
ACTIVE_LINGER_SECONDS = 5.0

MEMBERS = (
    "screenshot",
    "zoom",
    "left_click",
    "right_click",
    "middle_click",
    "double_click",
    "triple_click",
    "left_click_drag",
    "mouse_move",
    "left_mouse_down",
    "left_mouse_up",
    "cursor_position",
    "scroll",
    "type",
    "key",
    "hold_key",
    "wait",
)
CLICKS = {
    "left_click": ("left", 1),
    "right_click": ("right", 1),
    "middle_click": ("middle", 1),
    "double_click": ("left", 2),
    "triple_click": ("left", 3),
}
KEY_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "option": "alt",
    "opt": "alt",
    "cmd": "super",
    "command": "super",
    "meta": "super",
    "win": "super",
    "windows": "super",
    "return": "enter",
    "esc": "escape",
    "del": "delete",
    "pageup": "page_up",
    "pgup": "page_up",
    "pagedown": "page_down",
    "pgdn": "page_down",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "spacebar": "space",
    "bksp": "backspace",
}
SPECIAL_KEYS = {
    "ctrl",
    "shift",
    "alt",
    "super",
    "enter",
    "tab",
    "escape",
    "backspace",
    "delete",
    "space",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "page_up",
    "page_down",
    "insert",
    "caps_lock",
    *(f"f{i}" for i in range(1, 25)),
}


def normalize_key(name: str) -> str:
    key = name.strip().lower().replace("-", "_")
    key = KEY_ALIASES.get(key, key)
    if key in SPECIAL_KEYS or len(key) == 1:
        return key
    raise ToolError(f"unknown key '{name}'")


def parse_combo(text: str | None) -> list[str]:
    if not text:
        return []
    return [normalize_key(k) for k in text.split("+") if k.strip()]


def visual_tokens(w: int, h: int) -> int:
    return math.ceil(w / 28) * math.ceil(h / 28)


def scaled_size(width: int, height: int, max_long_edge: int = MAX_LONG_EDGE) -> tuple[int, int]:
    """Largest size ≤ the long-edge cap that also fits the API's visual-token budget."""
    scale = min(1.0, max_long_edge / max(width, height), API_MAX_LONG_EDGE / max(width, height))
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    while visual_tokens(w, h) > API_MAX_VISUAL_TOKENS:
        scale *= 0.95
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
    return w, h


class ScreenBackend(Protocol):
    def physical_size(self) -> tuple[int, int]: ...
    def logical_size(self) -> tuple[int, int]: ...
    def capture(self) -> Any: ...  # PIL.Image at physical resolution


class InputBackend(Protocol):
    def move(self, x: int, y: int) -> None: ...
    def position(self) -> tuple[int, int]: ...
    def press(self, button: str) -> None: ...
    def release(self, button: str) -> None: ...
    def click(self, button: str, count: int) -> None: ...
    def scroll(self, dx: int, dy: int) -> None: ...
    def key_down(self, key: str) -> None: ...
    def key_up(self, key: str) -> None: ...
    def type_text(self, text: str) -> None: ...


class MssScreen:
    """Primary monitor via mss. Logical size comes from the input backend's coordinate space."""

    def __init__(self, logical: Callable[[], tuple[int, int]] | None = None) -> None:
        import mss

        self._mss = mss.mss()
        mon = self._mss.monitors[1]
        self._mon = mon
        self._logical = logical

    def physical_size(self) -> tuple[int, int]:
        shot = self._mss.grab(self._mon)
        return shot.width, shot.height

    def logical_size(self) -> tuple[int, int]:
        if self._logical is not None:
            return self._logical()
        return int(self._mon["width"]), int(self._mon["height"])

    def capture(self) -> Any:
        from PIL import Image

        shot = self._mss.grab(self._mon)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


class PynputInput:
    BUTTONS = ("left", "right", "middle")

    def __init__(self) -> None:
        from pynput import keyboard, mouse

        self._kb = keyboard.Controller()
        self._mouse = mouse.Controller()
        self._Key = keyboard.Key
        self._Button = mouse.Button

    def _k(self, key: str) -> Any:
        mapping = {
            "ctrl": "ctrl",
            "super": "cmd",
            "escape": "esc",
            "page_up": "page_up",
            "page_down": "page_down",
            "caps_lock": "caps_lock",
        }
        if len(key) == 1:
            return key
        return getattr(self._Key, mapping.get(key, key))

    def move(self, x: int, y: int) -> None:
        self._mouse.position = (x, y)

    def position(self) -> tuple[int, int]:
        x, y = self._mouse.position
        return int(x), int(y)

    def press(self, button: str) -> None:
        self._mouse.press(getattr(self._Button, button))

    def release(self, button: str) -> None:
        self._mouse.release(getattr(self._Button, button))

    def click(self, button: str, count: int) -> None:
        self._mouse.click(getattr(self._Button, button), count)

    def scroll(self, dx: int, dy: int) -> None:
        self._mouse.scroll(dx, dy)

    def key_down(self, key: str) -> None:
        self._kb.press(self._k(key))

    def key_up(self, key: str) -> None:
        self._kb.release(self._k(key))

    def type_text(self, text: str) -> None:
        self._kb.type(text)


class ComputerExecutor:
    def __init__(self, screen: ScreenBackend, inputs: InputBackend) -> None:
        self.screen = screen
        self.inputs = inputs
        self._lock = asyncio.Lock()
        self._held_keys: list[str] = []
        self._held_buttons: set[str] = set()
        self.running = False
        self.last_active = 0.0

    # --- state ---------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self.running or (time.monotonic() - self.last_active) < ACTIVE_LINGER_SECONDS

    def screenshot_size(self) -> tuple[int, int]:
        return scaled_size(*self.physical_size())

    def physical_size(self) -> tuple[int, int]:
        return self.screen.physical_size()

    def release_all(self) -> None:
        """Kill switch: let go of every key and mouse button we may be holding."""
        for key in reversed(self._held_keys):
            try:
                self.inputs.key_up(key)
            except Exception:  # noqa: S112 - best effort on every key
                continue
        self._held_keys.clear()
        for button in list(self._held_buttons):
            try:
                self.inputs.release(button)
            except Exception:  # noqa: S112
                continue
        self._held_buttons.clear()

    # --- coordinate mapping -----------------------------------------------------------
    def to_screen(self, point: Any) -> tuple[int, int]:
        if (
            not isinstance(point, (list, tuple))
            or len(point) != 2
            or not all(isinstance(v, (int, float)) for v in point)
        ):
            raise ToolError("coordinate must be [x, y]")
        sw, sh = self.screenshot_size()
        x, y = point
        if not (0 <= x < sw and 0 <= y < sh):
            raise ToolError(f"coordinate {list(point)} is outside the {sw}x{sh} screenshot")
        lw, lh = self.screen.logical_size()
        return round(x * lw / sw), round(y * lh / sh)

    def _png(self, image: Any, size: tuple[int, int]) -> bytes:
        img = image.resize(size) if image.size != size else image
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    # --- members ---------------------------------------------------------------------
    def _with_modifiers(self, text: str | None, action: Callable[[], None]) -> None:
        mods = parse_combo(text)
        for m in mods:
            self.inputs.key_down(m)
            self._held_keys.append(m)
        try:
            action()
        finally:
            for m in reversed(mods):
                self.inputs.key_up(m)
                if m in self._held_keys:
                    self._held_keys.remove(m)

    async def _sleep(self, seconds: float, abort: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(abort.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            return
        raise ToolError("stopped")

    async def run(self, member: str, p: dict[str, Any], abort: asyncio.Event) -> dict[str, Any]:
        if member not in MEMBERS:
            raise ToolError(f"unknown computer action '{member}'")
        async with self._lock:
            if abort.is_set():
                raise ToolError("stopped")
            self.running = True
            try:
                return await self._run(member, p, abort)
            except Exception:
                self.release_all()
                raise
            finally:
                self.running = False
                self.last_active = time.monotonic()

    async def _run(self, member: str, p: dict[str, Any], abort: asyncio.Event) -> dict[str, Any]:
        ok = {"text": "OK"}
        if member == "screenshot":
            image = await asyncio.to_thread(self.screen.capture)
            png = self._png(image, scaled_size(*image.size))
            return {"image": {"media_type": "image/png", "data": base64.b64encode(png).decode()}}
        if member == "zoom":
            region = p.get("region")
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise ToolError("region must be [x0, y0, x1, y1]")
            x0, y0, x1, y1 = (float(v) for v in region)
            if x1 <= x0 or y1 <= y0:
                raise ToolError("region must have positive width and height")
            image = await asyncio.to_thread(self.screen.capture)
            sw, sh = scaled_size(*image.size)
            fx, fy = image.size[0] / sw, image.size[1] / sh
            box = (
                max(0, round(x0 * fx)),
                max(0, round(y0 * fy)),
                min(image.size[0], round(x1 * fx)),
                min(image.size[1], round(y1 * fy)),
            )
            crop = image.crop(box)
            png = self._png(crop, scaled_size(*crop.size))
            return {"image": {"media_type": "image/png", "data": base64.b64encode(png).decode()}}
        if member in CLICKS:
            button, count = CLICKS[member]
            target = self.to_screen(p["coordinate"]) if p.get("coordinate") is not None else None

            def click() -> None:
                if target:
                    self.inputs.move(*target)
                self.inputs.click(button, count)

            self._with_modifiers(p.get("text"), click)
            return ok
        if member == "left_click_drag":
            start = self.to_screen(p.get("start_coordinate"))
            end = self.to_screen(p.get("coordinate"))

            def drag() -> None:
                self.inputs.move(*start)
                self.inputs.press("left")
                self._held_buttons.add("left")
                self.inputs.move(*end)
                self.inputs.release("left")
                self._held_buttons.discard("left")

            self._with_modifiers(p.get("text"), drag)
            return ok
        if member == "mouse_move":
            self.inputs.move(*self.to_screen(p.get("coordinate")))
            return ok
        if member == "left_mouse_down":
            self.inputs.press("left")
            self._held_buttons.add("left")
            return ok
        if member == "left_mouse_up":
            self.inputs.release("left")
            self._held_buttons.discard("left")
            return ok
        if member == "cursor_position":
            lx, ly = self.inputs.position()
            lw, lh = self.screen.logical_size()
            sw, sh = self.screenshot_size()
            return {"text": f"X={round(lx * sw / lw)}, Y={round(ly * sh / lh)}"}
        if member == "scroll":
            direction = p.get("scroll_direction")
            amount = p.get("scroll_amount", 3)
            if direction not in ("up", "down", "left", "right"):
                raise ToolError("scroll_direction must be up, down, left or right")
            if not isinstance(amount, int) or not 1 <= amount <= 100:
                raise ToolError("scroll_amount must be 1-100")
            dx, dy = {
                "up": (0, amount),
                "down": (0, -amount),
                "left": (-amount, 0),
                "right": (amount, 0),
            }[direction]
            target = self.to_screen(p["coordinate"]) if p.get("coordinate") is not None else None

            def scroll() -> None:
                if target:
                    self.inputs.move(*target)
                self.inputs.scroll(dx, dy)

            self._with_modifiers(p.get("text"), scroll)
            return ok
        if member == "type":
            text = p.get("text")
            if not isinstance(text, str) or len(text) > 10_000:
                raise ToolError("text must be a string up to 10,000 characters")
            for i in range(0, len(text), 50):
                if abort.is_set():
                    raise ToolError("stopped")
                self.inputs.type_text(text[i : i + 50])
                await asyncio.sleep(0)
            return ok
        if member == "key":
            combo = parse_combo(p.get("text"))
            if not combo:
                raise ToolError("text must name a key, e.g. 'ctrl+s'")
            repeat = p.get("repeat", 1)
            if not isinstance(repeat, int) or not 1 <= repeat <= 100:
                raise ToolError("repeat must be 1-100")
            for _ in range(repeat):
                if abort.is_set():
                    raise ToolError("stopped")
                for k in combo:
                    self.inputs.key_down(k)
                    self._held_keys.append(k)
                for k in reversed(combo):
                    self.inputs.key_up(k)
                    self._held_keys.remove(k)
            return ok
        if member == "hold_key":
            combo = parse_combo(p.get("text"))
            duration = p.get("duration")
            if not combo or not isinstance(duration, (int, float)) or not 0 < duration <= 300:
                raise ToolError("hold_key needs text and duration (0-300 s)")
            for k in combo:
                self.inputs.key_down(k)
                self._held_keys.append(k)
            try:
                await self._sleep(float(duration), abort)
            finally:
                for k in reversed(combo):
                    self.inputs.key_up(k)
                    if k in self._held_keys:
                        self._held_keys.remove(k)
            return ok
        # wait
        duration = p.get("duration")
        if not isinstance(duration, (int, float)) or not 0 <= duration <= 300:
            raise ToolError("duration must be 0-300 seconds")
        await self._sleep(float(duration), abort)
        return ok


_executor: ComputerExecutor | None = None


def configure(executor: ComputerExecutor | None) -> None:
    global _executor
    _executor = executor


def executor() -> ComputerExecutor | None:
    return _executor


def build_default_executor() -> ComputerExecutor | None:
    """Real screen + input, or None when no display/input access is available."""
    try:
        inputs = PynputInput()
        screen = MssScreen()
        screen.physical_size()
        return ComputerExecutor(screen, inputs)
    except Exception:
        return None


async def computer(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    ex = _executor
    if ex is None:
        raise ToolError("computer control is not available on this device")
    params = {k: v for k, v in a.items() if k != "member"}
    result = await ex.run(str(a.get("member", "")), params, ctx.abort)
    image = result.get("image")
    if image:
        ctx.thumbnail_png = base64.b64decode(image["data"])
    return result


COMPUTER_TOOLS = [
    Tool(
        "computer",
        "Control the screen, mouse and keyboard (Claude computer-use toolset members).",
        "act",
        computer,
        {
            "type": "object",
            "properties": {"member": {"type": "string", "enum": list(MEMBERS)}},
            "required": ["member"],
            "additionalProperties": True,
        },
    )
]
