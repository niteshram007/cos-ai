#!/usr/bin/env bash
# Build the signed release APK of the Android app, ready for deploy.sh release --android.
#
#   scripts/build_android.sh [--version X.Y.Z] [--server https://host] [--new-keystore]
#   scripts/deploy.sh release --version <desktop version> --android apps/android/build/release/chief-of-staff-android-X.Y.Z.apk
#
# Runbook: docs/runbooks/android-app.md (§4 build, §5 signing).
#
# - --server sets the server the app talks to (the server's PUBLIC_BASE_URL); without it the
#   cos.serverUrl in apps/android/gradle.properties is used. The address is built into the app.
# - Builds the COMMITTED code (HEAD) in a temporary git worktree: unfinished changes in the
#   working tree never end up in a release.
# - Signs with the release keystore ~/.cos-android/cos-release.jks (alias cos-release), named by
#   ~/.cos-android/signing.properties. Every release must use the SAME keystore: phones only
#   install an update signed with the key of the installed app. --new-keystore creates it (once,
#   ever); keytool asks for its password.
# - The keystore password is read from COS_ANDROID_STORE_PASSWORD, or asked for (not echoed).
#   It is never written to disk.
# - Toolchain: $JAVA_HOME and $ANDROID_HOME, else ~/android-toolchain/{jdk-17,sdk}.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEYDIR="$HOME/.cos-android"
KEYSTORE="$KEYDIR/cos-release.jks"
PROPS="$KEYDIR/signing.properties"
OUT_DIR="$ROOT/apps/android/build/release"
VERSION=""
SERVER=""
NEW_KEYSTORE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --version) VERSION="${2#v}"; shift 2 ;;
    --server) SERVER="${2%/}"; shift 2 ;;
    --new-keystore) NEW_KEYSTORE=1; shift ;;
    *) echo "usage: scripts/build_android.sh [--version X.Y.Z] [--server https://host] [--new-keystore]" >&2; exit 2 ;;
  esac
done
die() { echo "error: $*" >&2; exit 1; }
cd "$ROOT"

# ---- Toolchain
T="$HOME/android-toolchain"
export JAVA_HOME="${JAVA_HOME:-$T/jdk-17}"
export ANDROID_HOME="${ANDROID_HOME:-$T/sdk}"
export PATH="$JAVA_HOME/bin:$PATH"
[[ -x "$JAVA_HOME/bin/java" ]] || die "no JDK 17 at $JAVA_HOME (see docs/runbooks/android-app.md §4)"
[[ -d "$ANDROID_HOME/platforms" ]] || die "no Android SDK at $ANDROID_HOME (see docs/runbooks/android-app.md §4)"
APKSIGNER="$(ls -d "$ANDROID_HOME"/build-tools/*/apksigner 2>/dev/null | sort -V | tail -1)"
[[ -x "$APKSIGNER" ]] || die "apksigner not found under $ANDROID_HOME/build-tools"

[[ -n "$VERSION" ]] || VERSION="$(grep -E '^cos.version=' apps/android/gradle.properties | cut -d= -f2 | tr -d ' ')"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must be X.Y.Z (got '$VERSION')"
[[ -n "$SERVER" ]] || SERVER="$(grep -E '^cos.serverUrl=' apps/android/gradle.properties | cut -d= -f2- | tr -d ' ')"
[[ "$SERVER" =~ ^https://[^/]+$ ]] || die "server must look like https://host[:port] (got '$SERVER')"
CA="$ROOT/apps/android/certs/cos-ca.crt"   # not in git: it rotates with the server
[[ -f "$CA" ]] || die "missing $CA (the server's CA certificate; see docs/runbooks/android-app.md)"

# ---- Release keystore
if [[ ! -f "$KEYSTORE" ]]; then
  [[ $NEW_KEYSTORE == 1 ]] || die "no release keystore at $KEYSTORE. If no Android release was ever published, run again with --new-keystore; otherwise copy the existing keystore here (a new one can't update installed apps)."
  mkdir -p "$KEYDIR" && chmod 700 "$KEYDIR"
  echo "==> Creating the release keystore. Choose a strong password and store it in your password manager."
  keytool -genkeypair -v -keystore "$KEYSTORE" -alias cos-release -keyalg RSA -keysize 4096 \
    -validity 10000 -dname "CN=COS AI, O=Chief of Staff"
  chmod 600 "$KEYSTORE"
  echo "Created $KEYSTORE. Back it up now (encrypted, two places), with the password kept separately."
fi
if [[ ! -f "$PROPS" ]]; then
  printf 'storeFile=%s\nkeyAlias=cos-release\n' "$KEYSTORE" >"$PROPS"
  chmod 600 "$PROPS"
fi
if [[ -z "${COS_ANDROID_STORE_PASSWORD:-}" ]]; then
  read -rs -p "Release keystore password: " COS_ANDROID_STORE_PASSWORD; echo
fi
export COS_ANDROID_STORE_PASSWORD

# ---- Build the committed code in a clean worktree
if [[ -n "$(git status --porcelain -- apps/android)" ]]; then
  echo "note: apps/android has uncommitted changes; they are NOT in this build (HEAD $(git rev-parse --short HEAD) is)."
fi
work="$(mktemp -d)"
cleanup() { cd "$ROOT"; git worktree remove --force "$work/src" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT
git worktree add --detach --quiet "$work/src" HEAD
cd "$work/src/apps/android"
echo "sdk.dir=$ANDROID_HOME" >local.properties
echo "==> Building Android $VERSION for $SERVER (HEAD $(git rev-parse --short HEAD)): unit tests, then the signed release"
./gradlew --no-daemon --quiet \
  -Pcos.version="$VERSION" -Pcos.serverUrl="$SERVER" -Pcos.caCert="$CA" -Pcos.signingProperties="$PROPS" \
  testDebugUnitTest assembleRelease

apk="app/build/outputs/apk/release/app-release.apk"
[[ -f "$apk" ]] || die "no signed APK was produced (is signing.properties right?)"
certs="$("$APKSIGNER" verify --print-certs "$apk")" || die "apksigner rejected the APK"
fingerprint="$(grep -m1 'certificate SHA-256 digest' <<<"$certs" | awk '{print $NF}')"
mkdir -p "$OUT_DIR"
out="$OUT_DIR/chief-of-staff-android-$VERSION.apk"
cp "$apk" "$out"

echo
echo "Signed APK:   $out ($(du -h "$out" | cut -f1))"
echo "Signing cert: SHA-256 $fingerprint"
echo "              (the same for every release; record it in docs/runbooks/android-app.md §5)"
echo "Publish:      scripts/deploy.sh release --version <desktop version> --android $out"
