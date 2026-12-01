"""Apps, notifications and clipboard."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
import webbrowser
from typing import Any
from urllib.parse import urlsplit

from cos_runtime.tools.base import (
    Refused,
    Tool,
    ToolContext,
    ToolError,
    is_executable_name,
    obj,
    req_str,
    url_origin,
)

_APP_NAME = re.compile(r"^[A-Za-z0-9 ._+-]{1,80}$")
CLIPBOARD_LIMIT = 100_000


def _platform() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


async def _exec(
    argv: list[str], *, stdin: bytes | None = None, timeout: float = 30
) -> tuple[int, str, str]:
    """Indirection point so tests can capture OS calls."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise ToolError("timed out") from exc
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _applescript_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ps_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# --- app_open --------------------------------------------------------------------------
# Characters a Windows shell would interpret. Nothing here goes through a shell any more; they
# are refused anyway as defense in depth (URLs may keep & and %, which they need).
_SHELL_META = re.compile(r'[&|^<>%"\r\n\x00]')
_URL_BAD = re.compile(r'[|^<>"`\s\x00-\x1f\x7f]')


def _start_windows(target: str) -> None:  # pragma: no cover - Windows only
    """ShellExecute "open" (no cmd.exe, so no metacharacter parsing). App names resolve from
    the system folder, never from the current directory."""
    os.startfile(target, "open", cwd=os.environ.get("SystemRoot", r"C:\Windows"))  # type: ignore[attr-defined]  # noqa: S606


def _open_url_windows(url: str) -> None:  # pragma: no cover - Windows only
    if not webbrowser.open(url, new=2):
        raise ToolError("could not open the link")


def classify_target(target: str) -> tuple[str, str]:
    """("url"|"file"|"app", normalised target) without touching the file system."""
    parts = urlsplit(target)
    has_scheme = bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", target))  # 2+ chars: not "C:\"
    if parts.scheme.lower() in ("http", "https") and parts.netloc:
        return "url", target
    if has_scheme:  # file:, javascript:, custom protocol handlers…
        raise Refused("only http(s) links, files in granted folders, or app names can be opened")
    if "/" in target or "\\" in target or target.startswith("~"):
        return "file", target
    return "app", target


def app_open_scope(a: dict[str, Any]) -> str | None:
    """ask_once scope: the web origin for links, the exact target for files and apps."""
    target = a.get("target")
    if not isinstance(target, str):
        return None
    origin = url_origin(target)
    return origin or f"target:{target.strip()}"


async def app_open(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    target = req_str(a, "target", max_len=2_000).strip()
    plat = _platform()
    kind, argv_target = classify_target(target)
    if kind != "url" and is_executable_name(target):
        raise Refused("programs and scripts are never opened by the agent")
    if kind == "url":
        if _URL_BAD.search(target):
            raise Refused("the link contains characters that are not allowed")
    elif _SHELL_META.search(target):
        raise Refused('the target contains characters that are not allowed (& | ^ < > % ")')
    if kind == "file":
        path = ctx.path(target, must_exist=True)
        argv_target = str(path)
        if is_executable_name(path.name):
            raise Refused("programs and scripts are never opened by the agent")
        if plat != "windows" and path.is_file() and os.access(path, os.X_OK):
            raise Refused("executable files are never opened by the agent")
    elif kind == "app":
        if not _APP_NAME.match(target):
            raise ToolError("invalid application name")

    if plat == "windows":
        try:
            if kind == "url":
                await asyncio.to_thread(_open_url_windows, argv_target)
            else:
                await asyncio.to_thread(_start_windows, argv_target)
        except OSError as exc:
            raise ToolError(f"could not open: {exc}"[:200]) from exc
        return {"opened": argv_target, "kind": kind}
    if plat == "macos":
        argv = ["open", "-a", argv_target] if kind == "app" else ["open", argv_target]
    else:
        if kind == "app":
            if not shutil.which("gtk-launch"):
                raise ToolError("opening apps by name needs gtk-launch on Linux")
            argv = ["gtk-launch", argv_target]
        else:
            argv = ["xdg-open", argv_target]
    code, _, err = await _exec(argv)
    if code != 0:
        raise ToolError(f"could not open: {err.strip()[:200]}")
    return {"opened": argv_target, "kind": kind}


async def app_script(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    script = req_str(a, "script", max_len=20_000)
    plat = _platform()
    if plat == "macos":
        argv = ["osascript", "-e", script]
    elif plat == "windows":
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    else:
        raise ToolError(
            "app scripting is available on macOS (AppleScript) and Windows (PowerShell)"
        )
    code, out, err = await _exec(argv, timeout=60)
    return {"exit_code": code, "stdout": out[:20_000], "stderr": err[:5_000]}


# --- notify ------------------------------------------------------------------------------
async def notify(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    title = str(a.get("title") or "Chief of Staff")[:120]
    message = req_str(a, "message", max_len=500)
    plat = _platform()
    if plat == "macos":
        script = (
            f"display notification {_applescript_str(message)} with title {_applescript_str(title)}"
        )
        argv = ["osascript", "-e", script]
    elif plat == "windows":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$n=New-Object System.Windows.Forms.NotifyIcon;"
            "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
            f"$n.ShowBalloonTip(5000,{_ps_str(title)},{_ps_str(message)},'Info');Start-Sleep 6"
        )
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]
    else:
        if not shutil.which("notify-send"):
            raise ToolError("notify-send is not installed")
        argv = ["notify-send", "--app-name=Chief of Staff", title, message]
    code, _, err = await _exec(argv)
    if code != 0:
        raise ToolError(f"notification failed: {err.strip()[:200]}")
    return {"notified": True}


# --- clipboard -----------------------------------------------------------------------------
def _clipboard_cmds() -> tuple[list[str], list[str]]:
    plat = _platform()
    if plat == "macos":
        return ["pbpaste"], ["pbcopy"]
    if plat == "windows":
        return (
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
            ["powershell", "-NoProfile", "-Command", "$input | Set-Clipboard"],
        )
    if shutil.which("wl-paste") and shutil.which("wl-copy"):
        return ["wl-paste", "--no-newline"], ["wl-copy"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard"]
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--input"]
    raise ToolError("no clipboard tool found (install wl-clipboard or xclip)")


async def clipboard_read(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    read_cmd, _ = _clipboard_cmds()
    code, out, err = await _exec(read_cmd)
    if code != 0:
        raise ToolError(f"clipboard read failed: {err.strip()[:200]}")
    return {"text": out[:CLIPBOARD_LIMIT], "truncated": len(out) > CLIPBOARD_LIMIT}


async def clipboard_write(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    text = a.get("text")
    if not isinstance(text, str) or len(text) > CLIPBOARD_LIMIT:
        raise ToolError(f"'text' must be a string up to {CLIPBOARD_LIMIT} characters")
    _, write_cmd = _clipboard_cmds()
    code, _, err = await _exec(write_cmd, stdin=text.encode())
    if code != 0:
        raise ToolError(f"clipboard write failed: {err.strip()[:200]}")
    return {"written": len(text)}


SYSTEM_TOOLS = [
    Tool(
        "app_open",
        "Open an http(s) link in the default browser, a file from a granted folder in its default "
        "app, or an application by name. Each new site, file or app needs the CEO's approval "
        "once per task; programs and scripts are never opened.",
        "act",
        app_open,
        obj({"target": {"type": "string"}}, ["target"]),
        scope=app_open_scope,
    ),
    Tool(
        "app_script",
        "Run an AppleScript (macOS) or PowerShell (Windows) automation.",
        "act",
        app_script,
        obj({"script": {"type": "string"}}, ["script"]),
    ),
    Tool(
        "notify",
        "Show a desktop notification to the CEO.",
        "read",
        notify,
        obj({"title": {"type": "string"}, "message": {"type": "string"}}, ["message"]),
    ),
    Tool("clipboard_read", "Read the clipboard text.", "act", clipboard_read, obj({})),
    Tool(
        "clipboard_write",
        "Put text on the clipboard.",
        "draft",
        clipboard_write,
        obj({"text": {"type": "string"}}, ["text"]),
    ),
]
