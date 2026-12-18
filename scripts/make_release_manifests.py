#!/usr/bin/env python3
"""Build the two desktop release manifests from a GitHub release's asset list.

    python3 scripts/make_release_manifests.py \\
        --version 0.2.0 --assets assets.json --sig-dir sigs/ \\
        --base-url https://github.com/OWNER/REPO/releases/download/desktop-v0.2.0 \\
        --out-dir out/ [--notes-file NOTES.md] [--pub-date 2026-11-28T00:00:00Z]

Inputs
  assets.json  output of `gh release view <tag> --json assets` ({"assets": [{name, size}]})
               or a bare list of {name, size}.
  sig-dir      the downloaded `*.sig` assets (Tauri updater signatures, minisign/base64).
  base-url     where the assets will be downloadable once the release is published (GitHub
               release download URL, or a CDN/blob mirror). Asset names are appended.

Outputs (in out-dir)
  desktop/latest.json   Tauri v2 updater manifest: {version, notes, pub_date, platforms{...}}
  releases/latest.json  landing-page manifest (apps/web/lib/releases.ts → ReleaseManifest)

Stdlib only, so it runs on any CI runner without installing anything.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

ARM = re.compile(r"(?i)(?:^|[._-])(aarch64|arm64)(?:[._-]|$)")
X64 = re.compile(r"(?i)(?:^|[._-])(x64|x86_64|amd64)(?:[._-]|$)")


def arch_of(name: str) -> str | None:
    if ARM.search(name):
        return "aarch64"
    if X64.search(name):
        return "x86_64"
    return None


def kind_of(name: str) -> str | None:
    n = name.lower()
    if n.endswith(".sig"):
        return None
    for suffix, kind in (
        (".app.tar.gz", "app"),
        (".dmg", "dmg"),
        ("-setup.exe", "nsis"),
        (".exe", "nsis"),
        (".msi", "msi"),
        (".appimage", "appimage"),
        (".deb", "deb"),
        (".rpm", "rpm"),
    ):
        if n.endswith(suffix):
            return kind
    return None


def human_size(size: Any) -> str | None:
    if not isinstance(size, (int, float)) or size <= 0:
        return None
    mb = size / (1024 * 1024)
    return f"{mb:.0f} MB" if mb >= 10 else f"{mb:.1f} MB"


def load_assets(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text())
    assets = data.get("assets", []) if isinstance(data, dict) else data
    return [a for a in assets if isinstance(a, dict) and isinstance(a.get("name"), str)]


def classify(assets: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Map (kind, arch) → asset. Windows/Linux builds without an arch token are x86_64."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for asset in sorted(assets, key=lambda a: a["name"]):
        kind = kind_of(asset["name"])
        if not kind:
            continue
        arch = arch_of(asset["name"]) or ("x86_64" if kind in ("nsis", "msi", "appimage", "deb", "rpm") else None)
        if not arch:
            continue
        out.setdefault((kind, arch), asset)
    return out


def updater_manifest(
    version: str,
    notes: str,
    pub_date: str,
    found: dict[tuple[str, str], dict[str, Any]],
    sigs: dict[str, str],
    base_url: str,
) -> dict[str, Any]:
    """Tauri v2 updater format. Keys `{os}-{arch}-{installer}` win over `{os}-{arch}`."""

    def entry(asset: dict[str, Any]) -> dict[str, str] | None:
        sig = sigs.get(asset["name"] + ".sig")
        if not sig:
            return None
        return {"signature": sig, "url": f"{base_url}/{quote(asset['name'])}"}

    platforms: dict[str, dict[str, str]] = {}
    plan = [
        # (updater key, (kind, arch)) — first match for the bare key wins.
        ("darwin-aarch64", ("app", "aarch64"), "app"),
        ("darwin-x86_64", ("app", "x86_64"), "app"),
        ("windows-x86_64", ("nsis", "x86_64"), "nsis"),
        ("windows-x86_64", ("msi", "x86_64"), "msi"),
        ("windows-aarch64", ("nsis", "aarch64"), "nsis"),
        ("windows-aarch64", ("msi", "aarch64"), "msi"),
        ("linux-x86_64", ("appimage", "x86_64"), "appimage"),
        ("linux-aarch64", ("appimage", "aarch64"), "appimage"),
        # .deb installs look up `linux-x86_64-deb` first (tauri-plugin-updater 2.x installs it
        # with dpkg after asking for an administrator password); without it they'd be handed
        # the AppImage and fail.
        ("linux-x86_64", ("deb", "x86_64"), "deb"),
        ("linux-aarch64", ("deb", "aarch64"), "deb"),
    ]
    for key, which, installer in plan:
        asset = found.get(which)
        if not asset:
            continue
        e = entry(asset)
        if not e:
            continue
        platforms.setdefault(key, e)
        platforms[f"{key}-{installer}"] = e
    return {"version": version, "notes": notes, "pub_date": pub_date, "platforms": platforms}


def landing_manifest(
    version: str,
    notes: str,
    pub_date: str,
    found: dict[tuple[str, str], dict[str, Any]],
    base_url: str,
) -> dict[str, Any]:
    def url(asset: dict[str, Any]) -> str:
        return f"{base_url}/{quote(asset['name'])}"

    def release(options: list[tuple[tuple[str, str], str]]) -> dict[str, Any] | None:
        present = [(found[k], label) for k, label in options if k in found]
        if not present:
            return None
        (primary, label), rest = present[0], present[1:]
        out: dict[str, Any] = {"url": url(primary), "label": label}
        size = human_size(primary.get("size"))
        if size:
            out["size"] = size
        if rest:
            out["alternates"] = [{"label": lab, "url": url(a)} for a, lab in rest]
        return out

    return {
        "version": version,
        "notes": notes,
        "released_at": pub_date,
        "platforms": {
            "macos": release(
                [(("dmg", "aarch64"), "Apple silicon (.dmg)"), (("dmg", "x86_64"), "Intel (.dmg)")]
            ),
            "windows": release(
                [
                    (("nsis", "x86_64"), "Installer (.exe)"),
                    (("msi", "x86_64"), "MSI package (.msi)"),
                    (("nsis", "aarch64"), "ARM64 installer (.exe)"),
                ]
            ),
            "linux": release(
                [
                    (("appimage", "x86_64"), "AppImage"),
                    (("deb", "x86_64"), "Debian/Ubuntu (.deb)"),
                    (("rpm", "x86_64"), "Fedora/RHEL (.rpm)"),
                ]
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", required=True)
    p.add_argument("--assets", required=True, type=Path)
    p.add_argument("--sig-dir", required=True, type=Path)
    p.add_argument("--base-url", required=True)
    p.add_argument("--out-dir", required=True, type=Path)
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--pub-date")
    p.add_argument("--require-updater", action="store_true", help="fail if no updater signatures were found")
    args = p.parse_args(argv)

    version = args.version.removeprefix("desktop-v").removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        p.error(f"not a semver version: {args.version}")
    base_url = args.base_url.rstrip("/")
    if not base_url.startswith("https://"):
        p.error("--base-url must be https://")
    notes = args.notes_file.read_text().strip() if args.notes_file else f"Chief of Staff {version}"
    pub_date = args.pub_date or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    found = classify(load_assets(args.assets))
    sigs = {
        f.name: f.read_text().strip() for f in sorted(args.sig_dir.glob("*.sig")) if f.is_file()
    } if args.sig_dir.is_dir() else {}

    updater = updater_manifest(version, notes, pub_date, found, sigs, base_url)
    landing = landing_manifest(version, notes, pub_date, found, base_url)
    if args.require_updater and not updater["platforms"]:
        print("error: no signed updater artifacts found", file=sys.stderr)
        return 1

    for rel, data in (("desktop/latest.json", updater), ("releases/latest.json", landing)):
        out = args.out_dir / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=2) + "\n")
        print(f"wrote {out}")
    missing = [os for os, rel in landing["platforms"].items() if rel is None]
    if missing:
        print(f"warning: no downloads for {', '.join(missing)}", file=sys.stderr)
    print(f"updater platforms: {', '.join(sorted(updater['platforms'])) or '(none — unsigned build)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
