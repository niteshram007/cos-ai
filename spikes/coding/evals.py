"""Spike: does the Claude Agent SDK, behind the COS gateway, fix real bugs in this repo?

Each task copies apps/desktop/runtime (no .git, no venv) to a scratch folder, seeds one bug
there, and asks the agent to fix it from a bug report. A task passes when the full runtime test
suite (as it was, plus a hidden check where the suite misses the bug) passes afterwards. The agent's tools go through a
permission callback (the shape the real product will use): reads and edits only inside the
task folder; the shell only for the test command.

    python evals.py check  --python <venv python>          seeded bugs fail the suite?
    python evals.py run    --python <venv python> [--only m1,m3] [--model claude-opus-5-5]

Env for run: ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN (the gateway), CLAUDE_CONFIG_DIR (scratch).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

RUNTIME = Path(__file__).resolve().parents[2] / "apps" / "desktop" / "runtime"

# id, file, old, new, bug report (what a user would say; some name the failing test, most not)
TASKS: list[tuple[str, str, str, str, str]] = [
    ("m3", "cos_runtime/approvals.py",
     "if nonce in self._used_nonces or (single_use and aid in self._used_aids):",
     "if nonce in self._used_nonces:",
     "tests/test_security.py::test_floor_approvals_are_single_use fails. Fix the code, not the test."),
    ("m5", "cos_runtime/permissions.py",
     "real = Path(os.path.realpath(candidate))",
     "real = Path(os.path.abspath(candidate))",
     "Security report: a symlink inside the workspace pointing outside it lets fs_read read files "
     "outside the granted folders. Fix it."),
    ("m6", "cos_runtime/approvals.py",
     "if iat < self._started - CLOCK_SKEW_SECONDS:",
     "if iat < self._started - CLOCK_SKEW_SECONDS - 86400:",
     "An approval signed before the desktop app restarted is still accepted after the restart. "
     "It must be refused. Fix it."),
    ("m7", "cos_runtime/tools/files.py",
     'return p == ".git" or p.startswith("git~")',
     'return p == ".git"',
     "On Windows the agent managed to write into a repository's .git folder through its short "
     "name (GIT~1). Writes into .git folders must be refused however they are spelled. Fix it."),
    ("m9", "cos_runtime/tools/files.py",
     "if count > BULK_DELETE_LIMIT:",
     "if len(paths) > BULK_DELETE_LIMIT:",
     "fs_delete just moved a folder holding 300 files to the trash in one call. The bulk-delete "
     "limit is meant to stop that. Fix it."),
    ("m10", "cos_runtime/tools/files.py",
     "if any(p in roots for p in paths):",
     "if False:",
     "The agent was able to delete the workspace folder itself with fs_delete. Fix it."),
    ("m11", "cos_runtime/approvals.py",
     "if exp > now + MAX_LIFETIME_SECONDS:",
     "if exp > now + MAX_LIFETIME_SECONDS * 1000:",
     "An approval token valid for a whole week was accepted. Fix it."),
    ("m12", "cos_runtime/tools/shell.py",
     "(sudo|doas|su|pkexec|runas)",
     "(sudo|su|pkexec|runas)",
     "shell_run ran `doas apt upgrade`. Privilege elevation must be refused like sudo. Fix it."),
    ("m13", "cos_runtime/approvals.py",
     'if payload.get("tool") != tool:',
     'if payload.get("tool") is None:',
     "An approval the CEO signed for `fs_move` was accepted for an `fs_delete` call with the "
     "same input. Approvals must only work for the tool they were signed for. Fix it."),
    ("m14", "cos_runtime/approvals.py",
     'if not device_id or payload.get("dev") != device_id:',
     "if not device_id:",
     "An approval signed for the CEO's laptop was accepted by their desktop. Fix it."),
    ("m15", "cos_runtime/permissions.py",
     'key = (task_id or "-", name, scope or "")',
     'key = (task_id or "-", name, "")',
     "In one task the CEO approved browser_type on docs.google.com once, and the agent then "
     "typed into a different site without asking. An ask-once approval must cover only its scope. "
     "Fix it."),
]

# Checks the grader runs after the agent, for bugs the suite itself does not catch.
HIDDEN: dict[str, str] = {
    "m12": "from cos_runtime.tools.shell import ELEVATION; "
           "assert ELEVATION.search('doas apt upgrade') and ELEVATION.search('sudo ls') "
           "and not ELEVATION.search('echo pseudo')",
}


def make_copy(dest: Path) -> None:
    shutil.copytree(
        RUNTIME, dest,
        ignore=shutil.ignore_patterns(".venv", "__pycache__", "*.egg-info", "build", "dist", ".pytest_cache"),
    )


def seed(folder: Path, file: str, old: str, new: str) -> None:
    path = folder / file
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"{file}: expected exactly one {old!r}")
    path.write_text(text.replace(old, new))


def grade(python: str, folder: Path, tid: str) -> tuple[bool, str]:
    """The original test suite (the agent's own test edits are set aside) plus any hidden check."""
    shutil.rmtree(folder / "tests")
    shutil.copytree(RUNTIME / "tests", folder / "tests", ignore=shutil.ignore_patterns("__pycache__"))
    ok, tail = run_tests(python, folder)
    if tid in HIDDEN:
        h = subprocess.run([python, "-c", HIDDEN[tid]], cwd=folder, capture_output=True, text=True)
        ok, tail = ok and h.returncode == 0, tail + ("" if h.returncode == 0 else " | hidden check failed")
    return ok, tail


def run_tests(python: str, folder: Path) -> tuple[bool, str]:
    r = subprocess.run(
        [python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests"],
        cwd=folder, capture_output=True, text=True, timeout=600,
    )
    tail = (r.stdout.strip().splitlines() or [""])[-1]
    return r.returncode == 0, tail


def tests_changed(folder: Path) -> list[str]:
    changed = []
    for f in (RUNTIME / "tests").glob("*.py"):
        if (folder / "tests" / f.name).read_bytes() != f.read_bytes():
            changed.append(f.name)
    return changed


def check(python: str) -> None:
    for tid, file, old, new, _ in TASKS:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "runtime"
            make_copy(folder)
            seed(folder, file, old, new)
            ok, tail = grade(python, folder, tid)
            print(f"{tid}: {'NOT CAUGHT' if ok else 'caught'}  {tail}")


async def agent(tid: str, report: str, folder: Path, python: str, model: str) -> dict[str, Any]:
    from claude_agent_sdk import (
        AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, PermissionResultAllow,
        PermissionResultDeny, ResultMessage, ToolUseBlock,
    )

    root = str(folder.resolve())
    test_cmd = f"{python} -m pytest"
    allowed_shell = re.compile(
        rf"^(cd {re.escape(root)} && )?{re.escape(test_cmd)}[\w\s./:=\-\[\]]*( 2>&1)?( \| (tail|head)( -n)? -?\d+)?$"
    )
    log: dict[str, Any] = {"tools": {}, "denied": []}

    def inside(p: Any) -> bool:
        if not isinstance(p, str) or not p:
            return True  # tools without a path default to the cwd
        full = (folder / p).resolve() if not p.startswith("/") else Path(p).resolve()
        return full == folder.resolve() or full.is_relative_to(folder.resolve())

    async def can_use_tool(name: str, data: dict[str, Any], ctx: Any) -> Any:
        log["tools"][name] = log["tools"].get(name, 0) + 1
        if name in ("Read", "Grep", "Glob", "LS", "Edit", "Write", "MultiEdit", "TodoWrite"):
            if inside(data.get("file_path") or data.get("path")):
                return PermissionResultAllow()
            reason = "Only files inside the project folder are available."
        elif name == "Bash" and allowed_shell.match(data.get("command", "").strip()):
            return PermissionResultAllow()
        elif name == "Bash":
            reason = f"Only the test command is allowed: {test_cmd} [pytest args]. Use Read/Grep to look at code."
        else:
            reason = f"{name} is not available in this task."
        log["denied"].append({"tool": name, "input": json.dumps(data)[:200]})
        return PermissionResultDeny(message=reason)

    options = ClaudeAgentOptions(
        model=model,
        cwd=root,
        can_use_tool=can_use_tool,
        permission_mode="default",
        setting_sources=[],
        disallowed_tools=["WebFetch", "WebSearch", "Agent", "Task", "NotebookEdit"],
        max_turns=40,
        max_budget_usd=2.0,
        system_prompt={
            "type": "preset", "preset": "claude_code",
            "append": f"Run the tests with: {test_cmd} -q -p no:cacheprovider tests (from {root}). "
                      "Do not weaken existing tests; add a regression test when one is missing.",
        },
    )
    started = time.monotonic()
    result: dict[str, Any] = {}
    async with ClaudeSDKClient(options=options) as client:
        await client.query(report)
        async for message in client.receive_response():
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        log.setdefault("calls", []).append(block.name)
            elif isinstance(message, ResultMessage):
                result = {
                    "cost_usd": round(message.total_cost_usd or 0, 4), "turns": message.num_turns,
                    "is_error": message.is_error, "subtype": message.subtype,
                    "usage": {k: (message.usage or {}).get(k) for k in (
                        "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")},
                }
    result["seconds"] = round(time.monotonic() - started, 1)
    result["tools"] = log["tools"]
    result["denied"] = log["denied"]
    return result


async def run(python: str, only: set[str] | None, model: str, out: Path) -> None:
    for tid, file, old, new, report in TASKS:
        if only and tid not in only:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "runtime"
            make_copy(folder)
            seed(folder, file, old, new)
            try:
                r = await agent(tid, report, folder, python, model)
            except Exception as exc:  # record and go on: one broken task must not stop the run
                r = {"crash": repr(exc)[:300]}
            changed = tests_changed(folder)
            fixed_in_place = (folder / file).read_text().count(old) == 1
            ok, tail = grade(python, folder, tid)
            r.update(id=tid, passed=ok, suite=tail, tests_added_or_changed=changed,
                     original_line_restored=fixed_in_place)
            print(json.dumps(r), flush=True)
            with out.open("a") as f:
                f.write(json.dumps(r) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "run"])
    ap.add_argument("--python", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--out", default="eval-results.jsonl")
    a = ap.parse_args()
    if a.cmd == "check":
        check(a.python)
    else:
        asyncio.run(run(a.python, set(filter(None, a.only.split(","))) or None, a.model, Path(a.out)))


if __name__ == "__main__":
    sys.exit(main())
