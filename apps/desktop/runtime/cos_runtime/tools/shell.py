"""Shell tools.

shell_readonly — a strict allowlist of read-only commands, no shell, no pipes or redirection,
                 path arguments confined to granted folders. Auto by default.
shell_run      — arbitrary commands (floor: every use needs the CEO's approval).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import signal
import sys
from typing import Any

from cos_runtime.tools.base import Refused, Tool, ToolContext, ToolError, obj, req_str

OUTPUT_LIMIT = 64_000
_META = re.compile(r"[|;&<>`$\n\r]|\$\(")
ALLOWED: dict[str, set[str] | None] = {
    # command -> allowed subcommands (None = any arguments, subject to flag/path checks)
    "ls": None,
    "pwd": None,
    "cat": None,
    "head": None,
    "tail": None,
    "wc": None,
    "grep": None,
    "find": None,
    "stat": None,
    "file": None,
    "du": None,
    "df": None,
    "whoami": None,
    "date": None,
    "uname": None,
    "echo": None,
    "which": None,
    "ps": None,
    "uptime": None,
    "hostname": None,
    "tree": None,
    "git": {"status", "log", "diff", "show", "branch", "remote", "rev-parse", "ls-files"},
}
FORBIDDEN_FLAGS = {
    "find": {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprintf", "-fls"},
    "git": {"-c", "--exec-path", "--output", "-o"},
}
ELEVATION = re.compile(r"(^|[\s;&|(])(sudo|doas|su|pkexec|runas)(\s|$)", re.I)


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill the process and everything it started (pipes stay open while children live)."""
    if sys.platform.startswith("win"):
        with contextlib.suppress(Exception):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/T",
                "/F",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


async def _run(
    argv: list[str] | str, *, cwd: str, timeout: float, ctx: ToolContext, shell: bool
) -> dict[str, Any]:
    if shell:
        if sys.platform.startswith("win"):
            proc = await asyncio.create_subprocess_exec(
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                str(argv),
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        else:
            proc = await asyncio.create_subprocess_shell(  # noqa: S604 (approved by the CEO)
                str(argv),
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,  # own process group, so stop kills the whole tree
            )
    else:
        assert isinstance(argv, list)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=not sys.platform.startswith("win"),
        )
    communicate = asyncio.ensure_future(proc.communicate())
    aborted = asyncio.ensure_future(ctx.abort.wait())
    done, _ = await asyncio.wait(
        {communicate, aborted}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
    )
    if communicate not in done:
        await _kill_tree(proc)
        aborted.cancel()
        # Drain the pipes so the subprocess transport closes cleanly.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(communicate, 5)
        raise ToolError("stopped" if aborted in done else f"timed out after {timeout:.0f}s")
    aborted.cancel()
    out, err = communicate.result()
    return {
        "exit_code": proc.returncode,
        "stdout": out.decode("utf-8", "replace")[:OUTPUT_LIMIT],
        "stderr": err.decode("utf-8", "replace")[:OUTPUT_LIMIT],
        "truncated": len(out) > OUTPUT_LIMIT or len(err) > OUTPUT_LIMIT,
    }


def check_readonly(ctx: ToolContext, command: str) -> list[str]:
    if _META.search(command):
        raise Refused("pipes, redirection, chaining and substitution are not allowed here")
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise Refused(f"could not parse command: {exc}") from exc
    if not argv:
        raise Refused("empty command")
    prog = os.path.basename(argv[0])
    if prog not in ALLOWED or argv[0] != prog:
        raise Refused(f"'{argv[0]}' is not on the read-only allowlist (use shell_run)")
    subs = ALLOWED[prog]
    if subs is not None and (len(argv) < 2 or argv[1] not in subs):
        raise Refused(f"only these '{prog}' subcommands are read-only: {', '.join(sorted(subs))}")
    for arg in argv[1:]:
        if arg.split("=")[0] in FORBIDDEN_FLAGS.get(prog, set()):
            raise Refused(f"'{arg}' is not allowed with {prog}")
        if arg.startswith("-"):
            continue
        if "/" in arg or arg.startswith("~") or os.path.exists(os.path.join(ctx.workspace, arg)):
            ctx.path(arg)  # raises Refused when outside granted folders
    return argv


async def shell_readonly(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    argv = check_readonly(ctx, req_str(a, "command", max_len=2_000))
    return await _run(argv, cwd=str(ctx.workspace), timeout=30, ctx=ctx, shell=False)


async def shell_run(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    command = req_str(a, "command", max_len=10_000)
    if ELEVATION.search(command) and not ctx.approved:
        raise Refused("admin elevation needs the CEO's approval")
    cwd = ctx.path(a["cwd"], must_exist=True) if a.get("cwd") else ctx.workspace
    timeout = float(a.get("timeout", 60))
    if not 1 <= timeout <= 600:
        raise ToolError("timeout must be between 1 and 600 seconds")
    return await _run(command, cwd=str(cwd), timeout=timeout, ctx=ctx, shell=True)  # noqa: S604 - floor tool, approved


SHELL_TOOLS = [
    Tool(
        "shell_readonly",
        "Run a read-only command from an allowlist (ls, cat, grep, find, git status/log/diff…) "
        "in the workspace. No pipes or redirection; paths must be in granted folders.",
        "read",
        shell_readonly,
        obj({"command": {"type": "string"}}, ["command"]),
    ),
    Tool(
        "shell_run",
        "Run any shell command (needs the CEO's approval every time).",
        "act",
        shell_run,
        obj(
            {
                "command": {"type": "string"},
                "cwd": {"type": "string"},
                "timeout": {"type": "number", "description": "seconds, 1-600 (default 60)"},
            },
            ["command"],
        ),
        floor=True,
    ),
]
