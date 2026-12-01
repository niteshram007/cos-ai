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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cos_runtime.tools.base import Refused, Tool, ToolContext, ToolError, obj, req_str

OUTPUT_LIMIT = 64_000
_META = re.compile(r"[|;&<>`$\n\r]|\$\(")


@dataclass(frozen=True)
class CmdSpec:
    """What a read-only command may be given. Anything not listed is refused.

    flags       standalone flags; single-letter ones may be combined ("-la")
    valued      flags whose next argument is a value, not a path ("-n 5"; "-n5" for digits)
    path_valued flags whose next argument is a path (confined to granted folders)
    long_valued "--name=" prefixes; the value must not look like a path
    positional  "path" (confined), "text" (free text, never read as a file), "none"
    words       bare words accepted as-is (e.g. `ps aux`)
    numeric     "-5" shorthand (head/tail/git log)
    """

    flags: frozenset[str] = frozenset()
    valued: frozenset[str] = frozenset()
    path_valued: frozenset[str] = frozenset()
    long_valued: frozenset[str] = frozenset()
    positional: str = "path"
    words: frozenset[str] = frozenset()
    numeric: bool = False


def _spec(
    flags: str = "",
    valued: str = "",
    long_valued: str = "",
    positional: str = "path",
    words: str = "",
    numeric: bool = False,
    path_valued: str = "",
) -> CmdSpec:
    return CmdSpec(
        frozenset(flags.split()),
        frozenset(valued.split()),
        frozenset(path_valued.split()),
        frozenset(long_valued.split()),
        positional,
        frozenset(words.split()),
        numeric,
    )


COMMANDS: dict[str, CmdSpec] = {
    "ls": _spec("-l -a -A -h -t -S -r -1 -d -F -R --all --almost-all --human-readable"),
    "pwd": _spec(positional="none"),
    "cat": _spec("-n -b -A -e -s -v -T -E"),
    "head": _spec(valued="-n -c", numeric=True),
    "tail": _spec(valued="-n -c", numeric=True),
    "wc": _spec("-l -w -c -m -L"),
    "grep": _spec(
        "-i -n -r -l -L -c -v -w -x -E -F -o -h -H -s -I --color=never",
        valued="-e -A -B -C -m",
        long_valued="--include= --exclude= --exclude-dir= --regexp= --max-count=",
        positional="grep",
    ),
    "find": _spec(positional="find"),
    "stat": _spec("-L -t", valued="-c", long_valued="--format=", positional="path"),
    "file": _spec("-b -i -L --mime-type --mime --brief"),
    "du": _spec("-s -h -a -c -k -m", valued="-d", long_valued="--max-depth="),
    "df": _spec("-h -k -T -l"),
    "whoami": _spec(positional="none"),
    "date": _spec("-u -R --utc", positional="date"),
    "uname": _spec("-a -s -r -m -n -v -o -p", positional="none"),
    "echo": _spec("-n -e -E", positional="text"),
    "which": _spec("-a", positional="text"),
    "ps": _spec("-e -f -A -a -x -l -F", positional="none", words="aux ax axu"),
    "uptime": _spec("-p -s", positional="none"),
    "hostname": _spec("-s -i -I -d", positional="none"),
    "tree": _spec("-a -d -h -s -D -C -n --noreport --dirsfirst", valued="-L -I -P"),
}
# git: only these read-only subcommands, each with its own flags.
_DIFF_FLAGS = (
    "--stat --shortstat --numstat --name-only --name-status --no-color -w --ignore-all-space "
    "-b --ignore-space-change -p --patch --minimal --summary"
)
GIT: dict[str, CmdSpec] = {
    "status": _spec(
        "-s --short -b --branch --porcelain --long -u --ignored --no-renames",
        long_valued="--porcelain= --untracked-files=",
    ),
    "diff": _spec(
        _DIFF_FLAGS + " --cached --staged",
        valued="-U",
        long_valued="--unified= --diff-filter= --stat=",
    ),
    "log": _spec(
        _DIFF_FLAGS
        + " --oneline --graph --decorate --all --no-merges --merges --reverse --abbrev-commit"
        " --first-parent --date-order --topo-order",
        valued="-n",
        long_valued="--since= --until= --after= --before= --author= --grep= --max-count= "
        "--format= --pretty= --date= --skip=",
        numeric=True,
    ),
    "show": _spec(
        _DIFF_FLAGS + " --oneline --no-patch -s --abbrev-commit",
        long_valued="--format= --pretty= --date=",
    ),
    # Listing only: no -d/-D/-m/-M/-c/-C/-u/--set-upstream-to/--edit-description, no names.
    "branch": _spec(
        "-a --all -r --remotes -v -vv --list --show-current --no-color --merged --no-merged",
        positional="none",
    ),
    "rev-parse": _spec(
        "--show-toplevel --abbrev-ref --short --verify --is-inside-work-tree --show-prefix "
        "--symbolic-full-name -q --quiet --git-dir",
    ),
    "ls-files": _spec(
        "-c --cached -m --modified -o --others -d --deleted --exclude-standard -s --stage -i "
        "--ignored --directory",
    ),
}
_FIND_PREDICATES = frozenset(
    "-print -print0 -empty -not ! ( ) -o -a -and -or -true -false -prune -depth -readable "
    "-nowarn".split()
)
_FIND_VALUED = frozenset(
    "-name -iname -type -maxdepth -mindepth -mtime -mmin -atime -amin -ctime -cmin -size -path "
    "-ipath -wholename -iwholename -regex -iregex -user -group -perm -links".split()
)
_FIND_PATH_VALUED = frozenset("-newer -anewer -cnewer".split())
_NULL = os.devnull  # "/dev/null", or "nul" on Windows
# Repository config is untrusted (anything in a granted folder may have been written by the
# agent): command-line config has the highest precedence and turns off everything in git that
# can run another program.
GIT_SAFE_CONFIG = [
    "-c", "core.fsmonitor=false",
    "-c", f"core.hooksPath={_NULL}",
    "-c", "diff.external=",
    "-c", "core.pager=cat",
    "-c", "core.sshCommand=false",
    "-c", "core.gitProxy=",
    "-c", "protocol.allow=never",
    "-c", "safe.bareRepository=explicit",
    "-c", "log.showSignature=false",
    "-c", "gpg.program=false",
    "-c", "gpg.ssh.program=false",
    "-c", "gpg.x509.program=false",
    "-c", "core.untrackedCache=false",
    "-c", "diff.ignoreSubmodules=all",
    "-c", "status.submoduleSummary=false",
    "-c", "submodule.recurse=false",
]  # fmt: skip
GIT_NO_EXT = {"diff", "log", "show"}  # also get --no-ext-diff --no-textconv


def git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": _NULL,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
        }
    )
    return env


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
    argv: list[str] | str,
    *,
    cwd: str,
    timeout: float,
    ctx: ToolContext,
    shell: bool,
    env: dict[str, str] | None = None,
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
            env=env,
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


def _value_ok(value: str) -> bool:
    """A flag value that is not a path (so it can't name a file outside granted folders)."""
    return not (
        "/" in value or "\\" in value or value.startswith("~") or ".." in value or "\x00" in value
    )


def _check_args(ctx: ToolContext, prog: str, spec: CmdSpec, args: list[str]) -> None:
    def refuse(arg: str) -> Refused:
        return Refused(f"'{arg}' is not allowed with {prog} in read-only mode (use shell_run)")

    pattern_needed = spec.positional == "grep" and not any(
        a in ("-e",) or a.startswith("--regexp=") for a in args
    )
    in_find_expr = False
    only_positional = False
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if "-from" in arg.split("=")[0] and arg.startswith("-"):
            raise refuse(arg)  # --files0-from=, --exclude-from=, ...
        if spec.positional == "find":
            if not in_find_expr and not (arg.startswith("-") or arg in ("(", ")", "!")):
                ctx.path(arg)  # starting point
                continue
            in_find_expr = True
            if arg in _FIND_PREDICATES:
                continue
            if arg in _FIND_VALUED or arg in _FIND_PATH_VALUED:
                if i >= len(args):
                    raise Refused(f"'{arg}' needs a value")
                value = args[i]
                i += 1
                if arg in _FIND_PATH_VALUED:
                    ctx.path(value)
                continue
            raise refuse(arg)
        if not only_positional and arg == "--" and spec.positional != "none":
            only_positional = True
            continue
        if not only_positional and arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if eq:
                if name + "=" not in spec.long_valued and arg not in spec.flags:
                    raise refuse(arg)
                if not _value_ok(value):
                    raise refuse(arg)
            elif arg not in spec.flags:
                raise refuse(arg)
            continue
        if not only_positional and arg.startswith("-") and len(arg) > 1:
            if spec.numeric and arg[1:].isdigit():
                continue
            if arg in spec.valued:
                if i >= len(args):
                    raise Refused(f"'{arg}' needs a value")
                value = args[i]
                i += 1
                if arg == "-e" and spec.positional == "grep":
                    continue  # a search pattern, never read as a file
                if not _value_ok(value):
                    raise refuse(f"{arg} {value}")
                continue
            if arg[:2] in spec.valued and arg[2:].isdigit():
                continue
            if arg in spec.flags:
                continue
            if all(f"-{c}" in spec.flags for c in arg[1:]):
                continue
            raise refuse(arg)
        # positional
        if arg in spec.words:
            continue
        mode = spec.positional
        if mode == "grep" and pattern_needed:
            pattern_needed = False  # the search pattern
            continue
        if mode == "none":
            raise refuse(arg)
        if mode == "text":
            continue
        if mode == "date":
            if not arg.startswith("+"):
                raise refuse(arg)
            continue
        ctx.path(arg)  # "path"/"grep": raises Refused when outside granted folders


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
    if argv[0] != prog or (prog not in COMMANDS and prog != "git"):
        raise Refused(f"'{argv[0]}' is not on the read-only allowlist (use shell_run)")
    if prog == "git":
        if len(argv) < 2 or argv[1] not in GIT:
            raise Refused(f"only these 'git' subcommands are read-only: {', '.join(sorted(GIT))}")
        sub = argv[1]
        _check_args(ctx, f"git {sub}", GIT[sub], argv[2:])
        extra = ["--no-ext-diff", "--no-textconv"] if sub in GIT_NO_EXT else []
        return ["git", *GIT_SAFE_CONFIG, sub, *extra, *argv[2:]]
    _check_args(ctx, prog, COMMANDS[prog], argv[1:])
    return argv


def _looks_like_git_dir(folder: Path) -> bool:
    return (
        (folder / "HEAD").is_file() and (folder / "objects").is_dir() and (folder / "refs").is_dir()
    )


def check_git_discovery(cwd: Path) -> None:
    """Git would treat a folder holding HEAD, objects/ and refs/ as a bare repository and read
    its `config` (which the agent can write with fs_write). Newer git refuses that with
    safe.bareRepository=explicit; older git needs this check."""
    for folder in [cwd, *cwd.parents]:
        if (folder / ".git").exists():
            return
        if _looks_like_git_dir(folder):
            raise Refused(f"'{folder}' looks like a bare git repository; use shell_run")


async def shell_readonly(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    argv = check_readonly(ctx, req_str(a, "command", max_len=2_000))
    env = None
    if argv[0] == "git":
        check_git_discovery(Path(os.path.realpath(ctx.workspace)))  # noqa: ASYNC240 - a few stats
        env = git_env()
    return await _run(argv, cwd=str(ctx.workspace), timeout=30, ctx=ctx, shell=False, env=env)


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
