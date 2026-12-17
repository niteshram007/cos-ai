#!/usr/bin/env bash
# Build desktop installers for this OS (Linux or macOS; Windows: build_desktop.ps1),
# pointed at your server, ready for deploy.sh release.
#
#   scripts/build_desktop.sh https://172.16.5.123 [--new-key]
#   scripts/deploy.sh release --version 0.5.1 --from apps/desktop/src-tauri/target/release/bundle
#
# Runbook: docs/runbooks/desktop-build-macos-windows.md
#
# - Builds the Python runtime sidecar, then the Tauri app, for this machine's CPU
#   (an Apple silicon Mac builds the Apple silicon app; an Intel Mac builds the Intel app).
# - Update packages are signed with ~/.tauri/cos-updater.key. Every platform must use the SAME key
#   (copy it from the PC that built the previous release). If it is missing the build still works
#   but in-app updates are off for it. Pass --new-key only to start a new key, made once on one
#   machine (the 0.5.0 key was lost, so 0.5.1 starts one on the Mac; see the runbook).
# - Points the in-app updater at <server>/releases/desktop/latest.json.
# - macOS: signs with $APPLE_SIGNING_IDENTITY (Developer ID; notarizes when APPLE_ID,
#   APPLE_PASSWORD and APPLE_TEAM_ID are set too). Without it the app is ad-hoc signed: it runs,
#   but users must allow it once in System Settings > Privacy & Security ("Open Anyway").
# Bump "version" in apps/desktop/src-tauri/tauri.conf.json before building a new release.
set -euo pipefail

SERVER="${1:?usage: scripts/build_desktop.sh <server URL, e.g. https://172.16.5.123> [--new-key]}"
SERVER="${SERVER%/}"
NEW_KEY=0
[[ "${2:-}" == "--new-key" ]] && NEW_KEY=1
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HOME/.cargo/bin:$PATH"
KEY="$HOME/.tauri/cos-updater.key"
BUNDLE="apps/desktop/src-tauri/target/release/bundle"
OS="$(uname -s)"

die() { echo "error: $*" >&2; exit 1; }
cd "$ROOT"

# ---- Prerequisites (checked up front so a long build doesn't fail halfway)
command -v cargo >/dev/null || die "Rust is not installed: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
command -v node >/dev/null || die "Node.js 20+ is not installed (https://nodejs.org or: brew install node@20)"
node_major="$(node -p 'process.versions.node.split(".")[0]')"
(( node_major >= 20 )) || die "Node.js $node_major found; 20 or newer is needed"
rust_minor="$(rustc --version | sed -E 's/^rustc 1\.([0-9]+).*/\1/')"
(( rust_minor >= 90 )) || die "Rust 1.$rust_minor found; 1.90 or newer is needed (rustup update stable)"
[[ "$OS" == Darwin ]] && { xcode-select -p >/dev/null 2>&1 || die "Xcode command line tools are missing: xcode-select --install"; }

# The runtime needs Python 3.10+. macOS ships 3.9 as python3, so look for a newer one first.
PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null && "$cand" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$cand"; break
  fi
done
[[ -n "$PY" ]] || die "Python 3.10+ is not installed (macOS: brew install python@3.12, or the python.org installer)"
# Debian/Ubuntu/Kali split venv support (ensurepip) into its own package.
"$PY" -c 'import ensurepip, venv' 2>/dev/null \
  || die "$PY can't create virtual environments: sudo apt install python$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')-venv"

VERSION="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' apps/desktop/src-tauri/tauri.conf.json)"
echo "==> Building COS AI desktop v$VERSION for $OS/$(uname -m) with $PY ($("$PY" -V 2>&1))"

# ---- JavaScript dependencies and the runtime's venv
[[ -d node_modules ]] || npm ci --no-audit --no-fund
if [[ ! -f "$KEY" && $NEW_KEY == 1 ]]; then
  mkdir -p "$(dirname "$KEY")" && chmod 700 "$(dirname "$KEY")"
  npx -w @cos/desktop tauri signer generate --ci -p "" -w "$KEY" >/dev/null
  chmod 600 "$KEY"
  echo "Created the update signing key at $KEY. Back it up and copy it to the other build machines."
fi
SIGNED=0
PUBONLY=0
if [[ -f "$KEY" && -f "$KEY.pub" ]]; then
  SIGNED=1
elif [[ -f "$KEY.pub" ]]; then
  # Only the public key (e.g. a CI build): the app checks updates against it, and this build's
  # update package is signed later on the machine that holds the private key
  # (scripts/sign_desktop_updates.sh), so the private key never leaves that machine.
  PUBONLY=1
  echo "note: only the public update key is here: sign the update package later with scripts/sign_desktop_updates.sh"
else
  echo "warning: no update signing key at $KEY: building WITHOUT in-app updates." >&2
  echo "         Copy cos-updater.key and cos-updater.key.pub from the previous build PC to ~/.tauri/" >&2
  echo "         (or pass --new-key if this is the first release ever)." >&2
fi

RUNTIME_VENV="apps/desktop/runtime/.venv"
# Recreate the venv if it was made with Python < 3.10, or is unfinished (no PyInstaller: an
# earlier run stopped while creating or filling it).
if [[ -e "$RUNTIME_VENV" ]] && ! "$RUNTIME_VENV/bin/python" -c 'import sys, PyInstaller; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "==> Recreating $RUNTIME_VENV (unfinished, or made with Python < 3.10)"
  rm -rf "$RUNTIME_VENV"
fi
if [[ ! -x "$RUNTIME_VENV/bin/python" ]]; then
  "$PY" -m venv "$RUNTIME_VENV"
  "$RUNTIME_VENV/bin/pip" install --quiet --upgrade pip
  "$RUNTIME_VENV/bin/pip" install --quiet -e "apps/desktop/runtime[build]"
  if [[ "$OS" == Linux ]]; then
    "$RUNTIME_VENV/bin/pip" install --quiet --no-deps "pynput>=1.7"
  fi
fi

# ---- Tauri config override for this build
case "$OS" in
  Linux) targets='["appimage", "deb"]' ;;
  Darwin) targets='["app", "dmg"]' ;;
  *) die "unsupported OS $OS (Windows: scripts/build_desktop.ps1)" ;;
esac
# Developer ID signing when configured; otherwise ad-hoc ("-") so the bundle and the sidecar carry
# a valid signature (unsigned arm64 apps downloaded from a browser are reported as "damaged").
mac_identity="${APPLE_SIGNING_IDENTITY:--}"
if [[ "$OS" == Darwin && "$mac_identity" == "-" ]]; then
  echo "warning: APPLE_SIGNING_IDENTITY is not set: the app is ad-hoc signed, not notarized." >&2
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
override="$work/override.json"
pubkey=""
[[ $SIGNED == 1 || $PUBONLY == 1 ]] && pubkey="$(cat "$KEY.pub")"
"$PY" - "$override" "$SERVER" "$pubkey" "$targets" "$OS" "$mac_identity" "$SIGNED" <<'EOF'
import json, sys
path, server, pubkey, targets, os_name, identity, signed = sys.argv[1:]
cfg = {
    "bundle": {"createUpdaterArtifacts": signed == "1", "targets": json.loads(targets)},
    "plugins": {"updater": {"endpoints": [f"{server}/releases/desktop/latest.json"]}},
}
if pubkey:
    cfg["plugins"]["updater"]["pubkey"] = pubkey
if os_name == "Darwin":
    cfg["bundle"]["macOS"] = {"signingIdentity": identity}
json.dump(cfg, open(path, "w"))
EOF

# On Linux the AppImage bundler downloads helper tools from GitHub with a short timeout; fetch
# them into Tauri's cache first so a slow connection doesn't fail the build.
if [[ "$OS" == Linux ]]; then
  cache="$HOME/.cache/tauri"
  mkdir -p "$cache"
  fetch() { [[ -s "$cache/$1" ]] || { curl -fsSL --retry 3 -o "$cache/$1.part" "$2" && mv "$cache/$1.part" "$cache/$1" && chmod 770 "$cache/$1"; }; }
  fetch AppRun-x86_64 https://github.com/tauri-apps/binary-releases/releases/download/apprun-old/AppRun-x86_64
  fetch linuxdeploy-x86_64.AppImage https://github.com/tauri-apps/binary-releases/releases/download/linuxdeploy-07333c6/linuxdeploy-x86_64.AppImage
  fetch linuxdeploy-plugin-appimage.AppImage https://github.com/linuxdeploy/linuxdeploy-plugin-appimage/releases/download/continuous/linuxdeploy-plugin-appimage-x86_64.AppImage
fi

# ---- Build. Old installers are removed first: Tauri never cleans the bundle folder, and a stale
# installer from an earlier version must not end up in this release.
rm -rf "$BUNDLE"
make desktop-sidecar
# macOS: the meeting-audio helper (ScreenCaptureKit + microphone), bundled next to the runtime
# (src-tauri/tauri.macos.conf.json). It needs Xcode 15+ (the macOS 14 SDK) and runs on macOS 13+.
if [[ "$OS" == Darwin ]]; then
  case "$(uname -m)" in arm64) swift_arch=arm64 triple=aarch64-apple-darwin ;; *) swift_arch=x86_64 triple=x86_64-apple-darwin ;; esac
  echo "==> Building the macOS audio helper (cos-audio-mac, $swift_arch)"
  xcrun swiftc -O -target "$swift_arch-apple-macos13.0" \
    -o "apps/desktop/src-tauri/binaries/cos-audio-mac-$triple" apps/desktop/mac-audio/main.swift \
    || die "the macOS audio helper didn't compile (Xcode 15 or newer is needed: xcode-select -p, softwareupdate)"
fi
# The sign-in screen starts with this server's address filled in.
export VITE_DEFAULT_SERVER="$SERVER"
if [[ $SIGNED == 1 ]]; then
  TAURI_SIGNING_PRIVATE_KEY="$(cat "$KEY")" TAURI_SIGNING_PRIVATE_KEY_PASSWORD="" \
    npm run build -w @cos/desktop -- --config "$override"
else
  npm run build -w @cos/desktop -- --config "$override"
fi

# Tauri names the macOS update package "Chief of Staff.app.tar.gz" (no version or CPU), so the
# release tooling can't tell Apple silicon from Intel. Give it the same suffix as the .dmg.
if [[ "$OS" == Darwin ]]; then
  case "$(uname -m)" in arm64) arch=aarch64 ;; *) arch=x64 ;; esac
  if [[ $PUBONLY == 1 ]]; then
    # Tauri makes the update package only when it can sign it; make the same .app.tar.gz here.
    for app in "$BUNDLE"/macos/*.app; do
      COPYFILE_DISABLE=1 tar -czf "$app.tar.gz" -C "$(dirname "$app")" "$(basename "$app")"
    done
  fi
  for f in "$BUNDLE"/macos/*.app.tar.gz "$BUNDLE"/macos/*.app.tar.gz.sig; do
    [[ -e "$f" ]] || continue
    base="$(basename "$f")"
    mv "$f" "$BUNDLE/macos/${base/.app.tar.gz/_${VERSION}_${arch}.app.tar.gz}"
  done
  # Verify the signature the app ships with (catches a broken sidecar signature before release).
  for app in "$BUNDLE"/macos/*.app; do
    codesign --verify --deep --strict "$app" && echo "codesign: $app verified"
    helper="$app/Contents/MacOS/cos-audio-mac"
    [[ -x "$helper" ]] || die "the audio helper is missing from $app (meeting recording won't work)"
    # Under the hardened runtime the helper may use the microphone only with this entitlement.
    if ! codesign -d --entitlements - "$helper" 2>/dev/null | grep -q device.audio-input; then
      echo "warning: $helper is signed without com.apple.security.device.audio-input:" >&2
      echo "         the microphone channel of meeting recordings may be silent. See the runbook." >&2
    fi
  done
fi

echo
echo "Installers (v$VERSION):"
find "$BUNDLE" -maxdepth 2 -type f \
  \( -name '*.AppImage' -o -name '*.deb' -o -name '*.dmg' -o -name '*.app.tar.gz' -o -name '*.sig' \) -print
echo "Publish: scripts/deploy.sh release --version $VERSION --from $BUNDLE"
