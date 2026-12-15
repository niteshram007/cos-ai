"""Spike: build the runtime sidecar with the Claude Agent SDK on this OS, then measure it.

Run from the repo root in a Python 3.10+ venv that has the runtime and the SDK:

    python -m venv .venv-spike
    .venv-spike/bin/pip install -e "apps/desktop/runtime[build]" claude-agent-sdk   (Windows: .venv-spike\\Scripts\\pip)
    .venv-spike/bin/python spikes/coding/build_probe.py

It builds `cos-runtime-probe` (the SDK's Python code inside, the engine as a separate file next
to it, as Linux showed is better), then prints sizes and the runtime's start time. With
ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN set (the spike gateway, see README) it also runs
probe-sdk and probe-tools through the frozen build. Send back everything it prints.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUNTIME = REPO / "apps" / "desktop" / "runtime"
OUT = REPO / "spikes" / "coding" / "build"
WIN = sys.platform.startswith("win")
EXE = ".exe" if WIN else ""


def mb(path: Path) -> str:
    return f"{path.stat().st_size / 1e6:.1f} MB"


def main() -> int:
    import claude_agent_sdk

    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / f"claude{EXE}"
    if not bundled.exists():
        print(f"no bundled engine at {bundled}")
        return 1
    plat = {"darwin": "darwin", "win32": "win32"}.get(sys.platform, "linux")
    hidden = [f"pynput.keyboard._{ {'darwin': 'darwin', 'win32': 'win32'}.get(plat, 'xorg') }",
              f"pynput.mouse._{ {'darwin': 'darwin', 'win32': 'win32'}.get(plat, 'xorg') }",
              "keyring.backends", "truststore"]
    cmd = [sys.executable, "-m", "PyInstaller", "--onefile", "--noconfirm", "--clean",
           "--name", "cos-runtime-probe", "--distpath", str(OUT), "--workpath", str(OUT / "work"),
           "--specpath", str(OUT), "--paths", str(RUNTIME),
           "--collect-submodules", "keyring.backends", "--collect-data", "fpdf",
           "--collect-data", "soundcard", "--collect-submodules", "claude_agent_sdk"]
    for h in hidden:
        cmd += ["--hidden-import", h]
    cmd.append(str(Path(__file__).with_name("sidecar_probe.py")))
    started = time.monotonic()
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    print(f"os: {platform.platform()} {platform.machine()}  python {platform.python_version()}  "
          f"sdk {claude_agent_sdk.__version__}")
    probe = OUT / f"cos-runtime-probe{EXE}"
    engine = OUT / f"claude{EXE}"
    shutil.copy2(bundled, engine)
    print(f"build: {time.monotonic() - started:.0f} s; runtime with SDK {mb(probe)}; engine {mb(engine)}")
    print("engine version:", subprocess.run([str(engine), "--version"], capture_output=True, text=True).stdout.strip())
    if sys.platform == "darwin":
        sig = subprocess.run(["codesign", "-dv", str(engine)], capture_output=True, text=True)
        print("engine signature:", " | ".join(line for line in sig.stderr.splitlines()
                                             if line.startswith(("Authority", "TeamIdentifier", "Runtime"))) or sig.stderr.strip())

    env = {**os.environ, "COS_RUNTIME_SECRET": "0123456789abcdef0123",
           "COS_DATA_DIR": tempfile.mkdtemp(prefix="cos-probe-data-")}
    for i in range(2):
        started = time.monotonic()
        p = subprocess.Popen([str(probe)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True)
        line = p.stdout.readline().strip() if p.stdout else ""
        print(f"runtime start {i + 1}: {time.monotonic() - started:.1f} s ({line[:40]})")
        p.kill()
        p.wait()

    if not os.environ.get("ANTHROPIC_BASE_URL"):
        print("ANTHROPIC_BASE_URL not set: skipping the gateway probes")
        return 0
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["CLAUDE_CONFIG_DIR"] = tempfile.mkdtemp(prefix="cos-probe-config-")
    for mode in ("probe-sdk", "probe-tools"):
        started = time.monotonic()
        r = subprocess.run([str(probe), mode, str(engine)], capture_output=True, text=True, env=env, timeout=300)
        result = [line for line in r.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
        print(f"{mode}: {(result or [r.stdout.strip()[-300:] or r.stderr.strip()[-300:]])[0]} "
              f"(wall {time.monotonic() - started:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
