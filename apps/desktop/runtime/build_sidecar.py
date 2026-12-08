"""Build the runtime into a single executable for Tauri's `externalBin`.

    python build_sidecar.py            # → ../src-tauri/binaries/cos-runtime-<target-triple>[.exe]
    python build_sidecar.py --out DIR  # write the binary somewhere else

Needs the `build` extra (PyInstaller). Tauri requires the target-triple suffix; the triple
comes from `rustc -vV` when available, else from the platform/arch.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE.parent / "src-tauri" / "binaries"


def target_triple() -> str:
    rustc = shutil.which("rustc")
    if rustc:
        out = subprocess.run([rustc, "-vV"], capture_output=True, text=True, check=False).stdout
        for line in out.splitlines():
            if line.startswith("host:"):
                return line.split(":", 1)[1].strip()
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(
        machine, machine
    )
    if sys.platform == "darwin":
        return f"{arch}-apple-darwin"
    if sys.platform.startswith("win"):
        return f"{arch}-pc-windows-msvc"
    return f"{arch}-unknown-linux-gnu"


def main() -> int:
    out_dir = OUT_DIR
    if "--out" in sys.argv:
        out_dir = Path(sys.argv[sys.argv.index("--out") + 1]).resolve()
    triple = target_triple()
    exe = ".exe" if sys.platform.startswith("win") else ""
    name = f"cos-runtime-{triple}"
    work = HERE / "build"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--noconfirm",
        "--clean",
        "--name",
        name,
        "--distpath",
        str(work / "dist"),
        "--workpath",
        str(work / "work"),
        "--specpath",
        str(work),
        # Dynamic imports PyInstaller can't see.
        "--hidden-import",
        "pynput.keyboard._xorg",
        "--hidden-import",
        "pynput.mouse._xorg",
        "--hidden-import",
        "pynput.keyboard._darwin",
        "--hidden-import",
        "pynput.mouse._darwin",
        "--hidden-import",
        "pynput.keyboard._win32",
        "--hidden-import",
        "pynput.mouse._win32",
        "--hidden-import",
        "keyring.backends",
        "--hidden-import",
        "truststore",
        "--collect-submodules",
        "keyring.backends",
        "--collect-data",
        "fpdf",
        # soundcard loads its C declarations (*.h) at import time.
        "--collect-data",
        "soundcard",
        str(HERE / "cos_runtime" / "__main__.py"),
    ]
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    built = work / "dist" / f"{name}{exe}"
    target = out_dir / f"{name}{exe}"
    shutil.copy2(built, target)
    print(f"sidecar: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
