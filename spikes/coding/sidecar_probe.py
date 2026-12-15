"""Spike: the desktop runtime sidecar with the Claude Agent SDK frozen into it (PyInstaller).

    cos-runtime-probe probe-sdk   [engine-path]   one plain SDK query through the gateway
    cos-runtime-probe probe-tools [engine-path]   one query that must use the shell and a file
    cos-runtime-probe ...                          anything else: the normal runtime

Env for the probes: ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN (the gateway), and a scratch
CLAUDE_CONFIG_DIR so the engine never touches the user's own Claude settings.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path


def probe(engine: str | None, tools: bool) -> int:
    import anyio
    from claude_agent_sdk import (
        AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, PermissionResultAllow,
        PermissionResultDeny, ResultMessage, TextBlock, ToolUseBlock,
    )

    folder = Path(tempfile.mkdtemp(prefix="cos-probe-"))
    (folder / "note.txt").write_text("the secret word is marmalade\n")
    used: list[str] = []

    async def can_use_tool(name: str, data: dict, ctx: object) -> object:
        used.append(name)
        if name == "Read":
            return PermissionResultAllow()
        if name in ("Bash", "PowerShell") and "engine-shell-ok" in data.get("command", ""):
            return PermissionResultAllow()
        return PermissionResultDeny(message="Not allowed in this probe.")

    if tools:
        prompt = ("Run the shell command `echo engine-shell-ok`, then read note.txt in the current "
                  "folder. Answer with the shell output and the secret word, nothing else.")
        expect: tuple[str, ...] = ("engine-shell-ok", "marmalade")
    else:
        prompt, expect = "Reply with exactly: frozen engine ok", ("frozen engine ok",)

    async def run() -> int:
        started = time.monotonic()
        extra = {"can_use_tool": can_use_tool} if tools else {"allowed_tools": []}
        options = ClaudeAgentOptions(
            model="claude-haiku-5-5",
            max_turns=6 if tools else 1,
            setting_sources=[],
            cwd=str(folder),
            cli_path=engine,
            **extra,
        )
        text = ""
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for b in message.content:
                        if isinstance(b, TextBlock):
                            text += b.text
                        elif isinstance(b, ToolUseBlock):
                            used.append(b.name)
                elif isinstance(message, ResultMessage):
                    ok = all(word in text.lower() for word in expect)
                    print(f"{'PASS' if ok else 'FAIL'} {sys.platform} answer={text.strip()[:120]!r} "
                          f"tools={sorted(set(used))} cost=${message.total_cost_usd or 0:.5f} "
                          f"seconds={time.monotonic() - started:.1f}")
                    return 0 if ok else 1
        return 1

    return anyio.run(run)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("probe-sdk", "probe-tools"):
        os.environ.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
        # Absolute: the probe runs the engine from its own temp folder.
        engine = str(Path(sys.argv[2]).resolve()) if len(sys.argv) > 2 else None
        sys.exit(probe(engine, sys.argv[1] == "probe-tools"))
    from cos_runtime.__main__ import main

    sys.exit(main())
