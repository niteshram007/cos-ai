#!/usr/bin/env python3
"""Stage desktop installers for the self-hosted download page (no GitHub needed).

    python3 scripts/publish_desktop_release.py --version 0.1.0 \\
        --from apps/desktop/src-tauri/target/release/bundle --from ~/Downloads/win-build \\
        --public-url https://172.16.5.123 --out build/releases [--previous old-latest.json]

Finds installers (.dmg, .app.tar.gz, .exe, .msi, .AppImage, .deb, .rpm) and their Tauri updater
signatures (*.sig) under each --from directory, copies them to <out>/<version>/ and writes:

  <out>/latest.json          landing-page manifest (the web app's "Download" buttons)
  <out>/desktop/latest.json  in-app updater manifest (only when signatures are present)

`scripts/deploy.sh release <out>` uploads <out> to the server's releases directory, which Nginx
serves at /releases/. Builds usually come from different machines (a Mac, a Windows PC, Linux),
so pass the server's current latest.json as --previous (deploy.sh does this): platforms you are
not publishing now keep their earlier download. The updater manifest never mixes versions, or
clients would loop on an "update" that installs an older build.

Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_release_manifests import (  # noqa: E402
    classify,
    kind_of,
    landing_manifest,
    updater_manifest,
)


VERSION_TOKEN = re.compile(r"(?<![0-9.])\d+\.\d+\.\d+(?![0-9])")


def built_for_other_version(name: str, version: str) -> bool:
    """True when the file name carries a version and it isn't `version`.

    Tauri never cleans target/release/bundle, so an older build's installer (e.g. a 0.4.0 .deb)
    sits next to the new one and must not be published under the new version. Names without a
    version (Tauri's macOS `Chief of Staff.app.tar.gz`) are kept.
    """
    if re.search(rf"(?<![0-9A-Za-z.]){re.escape(version)}(?![0-9A-Za-z])", name):
        return False
    return bool(VERSION_TOKEN.search(name))


def collect(sources: list[Path], version: str) -> tuple[list[Path], dict[str, Path]]:
    installers: dict[str, Path] = {}
    sigs: dict[str, Path] = {}
    for src in sources:
        if not src.exists():
            raise SystemExit(f"--from {src}: no such directory")
        files = [src] if src.is_file() else sorted(p for p in src.rglob("*") if p.is_file())
        for f in files:
            if built_for_other_version(f.name.removesuffix(".sig"), version):
                if not f.name.endswith(".sig"):
                    print(f"  skipping {f.name}: not built for v{version}", file=sys.stderr)
                continue
            if f.name.endswith(".sig"):
                sigs[f.name] = f
            elif kind_of(f.name):
                if f.name in installers and installers[f.name].stat().st_size != f.stat().st_size:
                    raise SystemExit(f"two different files are both named {f.name}")
                installers[f.name] = f
    return list(installers.values()), sigs


def merge_landing(new: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    if not previous:
        return new
    old_version = previous.get("version")
    for os_key, entry in (previous.get("platforms") or {}).items():
        if new["platforms"].get(os_key) or not entry:
            continue
        carried = dict(entry)
        if old_version and old_version != new["version"]:
            carried["label"] = f"{entry.get('label') or 'Download'} · v{old_version}"
        new["platforms"][os_key] = carried
    return new


def merge_updater(new: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    if previous and previous.get("version") == new["version"]:
        new["platforms"] = {**(previous.get("platforms") or {}), **new["platforms"]}
    return new


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", required=True)
    p.add_argument("--from", dest="sources", action="append", required=True, type=Path)
    p.add_argument("--public-url", required=True, help="PUBLIC_BASE_URL of the server, e.g. https://172.16.5.123")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--previous", type=Path, help="the server's current releases/latest.json")
    p.add_argument("--previous-updater", type=Path, help="the server's current releases/desktop/latest.json")
    args = p.parse_args(argv)

    version = args.version.removeprefix("v")
    installers, sig_files = collect(args.sources, version)
    if not installers:
        print("No installers found. Build them with `make desktop-build` on each OS first.", file=sys.stderr)
        return 1

    dest = args.out / version
    dest.mkdir(parents=True, exist_ok=True)
    assets = []
    for f in installers:
        shutil.copy2(f, dest / f.name)
        assets.append({"name": f.name, "size": f.stat().st_size})
        sig = sig_files.get(f.name + ".sig")
        if sig:
            shutil.copy2(sig, dest / sig.name)

    found = classify(assets)
    base_url = f"{args.public_url.rstrip('/')}/releases/{version}"
    notes = args.notes_file.read_text().strip() if args.notes_file else f"Chief of Staff {version}"
    pub_date = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def load(path: Path | None) -> dict[str, Any] | None:
        if not path or not path.exists() or path.stat().st_size == 0:
            return None
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            return None

    landing = merge_landing(landing_manifest(version, notes, pub_date, found, base_url), load(args.previous))
    (args.out / "latest.json").write_text(json.dumps(landing, indent=2) + "\n")

    sigs = {name: path.read_text().strip() for name, path in sig_files.items()}
    updater = merge_updater(
        updater_manifest(version, notes, pub_date, found, sigs, base_url), load(args.previous_updater)
    )
    if updater["platforms"]:
        (args.out / "desktop").mkdir(exist_ok=True)
        (args.out / "desktop" / "latest.json").write_text(json.dumps(updater, indent=2) + "\n")

    print(f"Staged {len(installers)} installer(s) for v{version} in {args.out}:")
    for os_key, entry in landing["platforms"].items():
        print(f"  {os_key:8} {entry['url'] if entry else '(none yet)'}")
    if not updater["platforms"]:
        print("  No updater signatures found: the download page works; in-app updates stay off for this version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
