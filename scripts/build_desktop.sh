#!/usr/bin/env bash
# Build signed desktop installers for this OS (Linux or macOS; Windows: build_desktop.ps1),
# pointed at your server, ready for deploy.sh release.
#
#   scripts/build_desktop.sh https://172.16.5.123
#   scripts/deploy.sh release --version 0.1.0 --from apps/desktop/src-tauri/target/release/bundle
#
# - Builds the Python runtime sidecar, then the Tauri app.
# - Signs update packages with ~/.tauri/cos-updater.key (created on first run; keep it safe:
#   later versions must be signed with the same key or installed apps will refuse the update).
# - Points the in-app updater at <server>/releases/desktop/latest.json.
# Bump "version" in apps/desktop/src-tauri/tauri.conf.json before building a new release.
set -euo pipefail

SERVER="${1:?usage: scripts/build_desktop.sh <server URL, e.g. https://172.16.5.123>}"
SERVER="${SERVER%/}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HOME/.cargo/bin:$PATH"
KEY="$HOME/.tauri/cos-updater.key"

command -v cargo >/dev/null || { echo "Rust is not installed (see apps/desktop/README.md)" >&2; exit 1; }
cd "$ROOT"

if [[ ! -f "$KEY" ]]; then
  mkdir -p "$(dirname "$KEY")" && chmod 700 "$(dirname "$KEY")"
  npx -w @cos/desktop tauri signer generate --ci -p "" -w "$KEY" >/dev/null
  chmod 600 "$KEY"
  echo "Created the update signing key at $KEY. Back it up somewhere safe."
fi

case "$(uname -s)" in
  Linux) targets='["appimage", "deb"]' ;;
  Darwin) targets='["app", "dmg"]' ;;
  *) targets='["nsis", "msi"]' ;;
esac

override="$(mktemp --suffix=.json 2>/dev/null || mktemp)"
trap 'rm -f "$override"' EXIT
python3 - "$override" "$SERVER" "$(cat "$KEY.pub")" "$targets" <<'EOF'
import json, sys
path, server, pubkey, targets = sys.argv[1:]
json.dump({
    "bundle": {"createUpdaterArtifacts": True, "targets": json.loads(targets)},
    "plugins": {"updater": {"pubkey": pubkey, "endpoints": [f"{server}/releases/desktop/latest.json"]}},
}, open(path, "w"))
EOF

# On Linux the AppImage bundler downloads helper tools from GitHub with a short timeout; fetch
# them into Tauri's cache first so a slow connection doesn't fail the build.
if [[ "$(uname -s)" == Linux ]]; then
  cache="$HOME/.cache/tauri"
  mkdir -p "$cache"
  fetch() { [[ -s "$cache/$1" ]] || { curl -fsSL --retry 3 -o "$cache/$1.part" "$2" && mv "$cache/$1.part" "$cache/$1" && chmod 770 "$cache/$1"; }; }
  fetch AppRun-x86_64 https://github.com/tauri-apps/binary-releases/releases/download/apprun-old/AppRun-x86_64
  fetch linuxdeploy-x86_64.AppImage https://github.com/tauri-apps/binary-releases/releases/download/linuxdeploy-07333c6/linuxdeploy-x86_64.AppImage
  fetch linuxdeploy-plugin-appimage.AppImage https://github.com/linuxdeploy/linuxdeploy-plugin-appimage/releases/download/continuous/linuxdeploy-plugin-appimage-x86_64.AppImage
fi

# Fresh machine (e.g. a Mac building for the first time): dependencies and the runtime's venv.
[[ -d node_modules ]] || npm ci --no-audit --no-fund
RUNTIME_VENV="apps/desktop/runtime/.venv"
if [[ ! -x "$RUNTIME_VENV/bin/python" ]]; then
  python3 -m venv "$RUNTIME_VENV"
  "$RUNTIME_VENV/bin/pip" install --quiet --upgrade pip
  "$RUNTIME_VENV/bin/pip" install --quiet -e "apps/desktop/runtime[build]"
  if [[ "$(uname -s)" == Linux ]]; then
    "$RUNTIME_VENV/bin/pip" install --quiet --no-deps "pynput>=1.7"
  fi
fi

make desktop-sidecar
TAURI_SIGNING_PRIVATE_KEY="$(cat "$KEY")" TAURI_SIGNING_PRIVATE_KEY_PASSWORD="" \
  npm run build -w @cos/desktop -- --config "$override"

echo
echo "Installers:"
find apps/desktop/src-tauri/target/release/bundle -maxdepth 2 -type f \
  \( -name '*.AppImage' -o -name '*.deb' -o -name '*.dmg' -o -name '*.exe' -o -name '*.msi' -o -name '*.app.tar.gz' \) -print
echo "Publish: scripts/deploy.sh release --version <version> --from apps/desktop/src-tauri/target/release/bundle"
