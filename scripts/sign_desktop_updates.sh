#!/usr/bin/env bash
# Sign desktop update packages that were built without the private update key (CI builds, see
# .github/workflows/desktop-installers.yml): writes <file>.sig next to each one, ready for
# deploy.sh release. Run it on the machine that holds ~/.tauri/cos-updater.key.
#
#   scripts/sign_desktop_updates.sh DIR [DIR ...]
#
# Signs *.app.tar.gz (macOS), *.AppImage (Linux), *-setup.exe and *.msi (Windows) that have no
# .sig yet. The key has no password (build_desktop.sh --new-key makes it that way).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEY="$HOME/.tauri/cos-updater.key"
[[ $# -gt 0 ]] || { echo "usage: scripts/sign_desktop_updates.sh DIR [DIR ...]" >&2; exit 2; }
[[ -f "$KEY" ]] || { echo "error: no private update key at $KEY" >&2; exit 1; }
cd "$ROOT"

signed=0
while IFS= read -r -d '' f; do
  [[ -f "$f.sig" ]] && { echo "already signed: $f"; continue; }
  npx -w @cos/desktop tauri signer sign -f "$KEY" -p "" "$f" >/dev/null
  [[ -s "$f.sig" ]] || { echo "error: signing $f produced no .sig" >&2; exit 1; }
  echo "signed: $f"
  signed=$((signed + 1))
done < <(find "$@" -type f \( -name '*.app.tar.gz' -o -name '*.AppImage' -o -name '*-setup.exe' -o -name '*.msi' \) -print0)
echo "$signed file(s) signed."
