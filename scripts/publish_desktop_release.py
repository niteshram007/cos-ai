#!/usr/bin/env python3
"""Stage desktop installers for the self-hosted download page (no GitHub needed).

    python3 scripts/publish_desktop_release.py --version 0.1.0 \\
        --from apps/desktop/src-tauri/target/release/bundle --from ~/Downloads/win-build \\
        --public-url https://172.16.5.123 --out build/releases [--previous old-latest.json]

Finds installers (.dmg, .app.tar.gz, .exe, .msi, .AppImage, .deb, .rpm) and their Tauri updater
signatures (*.sig) under each --from directory, copies them to <out>/<version>/ and writes:

  <out>/latest.json          landing-page manifest (the web app's "Download" buttons)
  <out>/desktop/latest.json  in-app updater manifest (only when signatures are present)

The Android app has its own version: `--android chief-of-staff-android-0.1.0.apk` (built and
signed by scripts/build_android.sh) is copied to <out>/android/<its version>/ and shown on the
download page next to the desktop apps. It can be published with or without desktop installers.

`scripts/deploy.sh release <out>` uploads <out> to the server's releases directory, which Nginx
serves at /releases/. Builds usually come from different machines (a Mac, a Windows PC, Linux),
so pass the server's current latest.json as --previous (deploy.sh does this): platforms you are
not publishing now keep their earlier download. The updater manifest never mixes versions, or
clients would loop on an "update" that installs an older build.

Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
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
    human_size,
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
        # The Android entry carries its own version; desktop ones take the release's.
        if os_key != "android" and old_version and old_version != new["version"]:
            carried["label"] = f"{entry.get('label') or 'Download'} · v{old_version}"
        new["platforms"][os_key] = carried
    return new


def android_version(apk: Path, given: str | None) -> str:
    version = (given or "").removeprefix("v")
    if not version:
        found = VERSION_TOKEN.search(apk.name)
        version = found.group(0) if found else ""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"--android {apk.name}: pass --android-version X.Y.Z (none in the file name)")
    return version


def stage_android(apk: Path, version: str, out: Path, public_url: str) -> dict[str, Any]:
    """Copy the APK to <out>/android/<version>/ and return its download-page entry."""
    if not apk.is_file() or apk.suffix.lower() != ".apk":
        raise SystemExit(f"--android {apk}: not an .apk file")
    with apk.open("rb") as f:
        if f.read(4) != b"PK\x03\x04":
            raise SystemExit(f"--android {apk}: not an APK (zip) file")
    name = f"chief-of-staff-android-{version}.apk"
    dest = out / "android" / version
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(apk, dest / name)
    digest = hashlib.sha256((dest / name).read_bytes()).hexdigest()
    (dest / f"{name}.sha256").write_text(f"{digest}  {name}\n")
    entry: dict[str, Any] = {
        "url": f"{public_url.rstrip('/')}/releases/android/{version}/{name}",
        "label": f"Android app (.apk) · v{version}",
        "version": version,
        "sha256": digest,
    }
    size = human_size(apk.stat().st_size)
    if size:
        entry["size"] = size
    return entry


def merge_updater(new: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    if previous and previous.get("version") == new["version"]:
        new["platforms"] = {**(previous.get("platforms") or {}), **new["platforms"]}
    return new


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", required=True)
    p.add_argument("--from", dest="sources", action="append", default=[], type=Path)
    p.add_argument("--android", type=Path, help="signed release APK (scripts/build_android.sh)")
    p.add_argument("--android-version", help="the APK's version (default: from its file name)")
    p.add_argument("--public-url", required=True, help="PUBLIC_BASE_URL of the server, e.g. https://172.16.5.123")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--previous", type=Path, help="the server's current releases/latest.json")
    p.add_argument("--previous-updater", type=Path, help="the server's current releases/desktop/latest.json")
    args = p.parse_args(argv)

    version = args.version.removeprefix("v")
    if not args.sources and not args.android:
        p.error("pass --from (desktop installers), --android (the APK), or both")
    installers, sig_files = collect(args.sources, version)
    if args.sources and not installers:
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

    previous = load(args.previous)
    if installers:
        landing = merge_landing(landing_manifest(version, notes, pub_date, found, base_url), previous)
    elif previous:  # Android only: the desktop downloads stay exactly as they are
        landing = previous
        landing.setdefault("platforms", {})
    else:
        landing = {"version": version, "notes": notes, "released_at": pub_date, "platforms": {}}
    if args.android:
        android = android_version(args.android, args.android_version)
        landing["platforms"]["android"] = stage_android(args.android, android, args.out, args.public_url)
    (args.out / "latest.json").write_text(json.dumps(landing, indent=2) + "\n")

    sigs = {name: path.read_text().strip() for name, path in sig_files.items()}
    updater = merge_updater(
        updater_manifest(version, notes, pub_date, found, sigs, base_url), load(args.previous_updater)
    )
    if installers and updater["platforms"]:
        (args.out / "desktop").mkdir(exist_ok=True)
        (args.out / "desktop" / "latest.json").write_text(json.dumps(updater, indent=2) + "\n")

    print(f"Staged {len(installers)} installer(s) for v{version} in {args.out}:")
    for os_key, entry in landing["platforms"].items():
        print(f"  {os_key:8} {entry['url'] if entry else '(none yet)'}")
    if installers and not updater["platforms"]:
        print("  No updater signatures found: the download page works; in-app updates stay off for this version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
