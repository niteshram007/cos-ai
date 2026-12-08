#!/usr/bin/env bash
# Run the backend (or desktop runtime) test suite on the server in a throwaway, resource-capped container.
#
#   COS_SERVER=user@172.16.5.123 scripts/ci_on_server.sh                 # whole suite
#   COS_SERVER=user@172.16.5.123 scripts/ci_on_server.sh -k recordings   # extra pytest args
#   COS_SERVER=user@172.16.5.123 scripts/ci_on_server.sh --runtime       # desktop runtime tests
#   COS_SERVER=user@172.16.5.123 scripts/ci_on_server.sh --ui            # desktop UI build, desktop+web typecheck, web lint
#   COS_SERVER=user@172.16.5.123 scripts/ci_on_server.sh --rust          # desktop shell cargo check/test (heavy)
#   COS_SERVER=user@172.16.5.123 scripts/ci_on_server.sh --clean         # remove CI images + files
#
# For machines without a local Python toolchain. It never touches the running app: the code is
# copied to ~/cos-ci (not ~/cos), the container is capped (1.5 CPU, 3 GB, low CPU priority) and
# removed after each run, and it has no network access to the app's containers.
# The test image (cos-ci-backend:<hash of pyproject.toml>) holds only the Python dependencies;
# it is rebuilt when backend/pyproject.toml changes. --clean removes it and ~/cos-ci.
set -euo pipefail

SERVER="${COS_SERVER:?set COS_SERVER, e.g. COS_SERVER=user@172.16.5.123}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30)
remote() { "${SSH[@]}" "$SERVER" "$@"; }

if [[ "${1:-}" == "--clean" ]]; then
  remote 'docker images --format "{{.Repository}}:{{.Tag}}" | grep "^cos-ci-" | xargs -r docker rmi; rm -rf ~/cos-ci; echo "CI images and ~/cos-ci (including the npm cache) removed"'
  exit 0
fi

# --ui: typecheck + build the desktop UI and typecheck the web app (Node 20 container).
if [[ "${1:-}" == "--ui" ]]; then
  echo "==> Copying the JavaScript workspaces to $SERVER:~/cos-ci/js"
  tar -C "$ROOT" --exclude='node_modules' --exclude='.next' --exclude='dist' --exclude='target' \
      --exclude='.venv' --exclude='runtime' -czf - package.json package-lock.json apps/desktop apps/web packages |
    remote 'set -e; rm -rf ~/cos-ci/js; mkdir -p ~/cos-ci/js ~/cos-ci/npm-cache; tar -xzf - -C ~/cos-ci/js'
  remote "docker run --rm --name cos-ci-ui --cpus=1.5 --memory=3g --memory-swap=3g --cpu-shares=128 \
    --user \$(id -u):\$(id -g) -e HOME=/tmp -e npm_config_cache=/npm-cache -v \$HOME/cos-ci/npm-cache:/npm-cache \
    -v \$HOME/cos-ci/js:/work -w /work node:20-slim sh -c '
      set -e
      npm ci --no-audit --no-fund --loglevel=error
      echo \"==> desktop: typecheck\"; npm run -s typecheck -w @cos/desktop
      echo \"==> desktop: build UI\"; npm run -s build:ui -w @cos/desktop >/dev/null
      echo \"==> web: typecheck\"; (cd apps/web && npx tsc --noEmit)
      echo \"==> web: lint\"; npm run -s lint -w @cos/web
      echo UI_CHECKS_OK'"
  exit 0
fi

# --rust: cargo check + cargo test of the desktop shell (apps/desktop/src-tauri). Needs the UI
# built first (Tauri embeds it), so it runs after --ui in the same ~/cos-ci/js tree. Heavy
# (~30 min the first time on 2 vCPUs): run it outside working hours. Cargo's registry and the
# build directory are kept under ~/cos-ci so later runs only rebuild what changed.
if [[ "${1:-}" == "--rust" ]]; then
  "${BASH_SOURCE[0]}" --ui
  rtag="cos-ci-rust:$(sed -n '/^FROM rust/,/^RUST_EOF/p' "${BASH_SOURCE[0]}" | sha256sum | cut -c1-12)"
  echo "==> Rust image $rtag"
  remote "docker image inspect $rtag >/dev/null 2>&1 && echo '    (cached)' || {
    set -e
    ctx=\$(mktemp -d)
    cat > \$ctx/Dockerfile <<'RUST_EOF'
FROM rust:1-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libwebkit2gtk-4.1-dev \
    libayatana-appindicator3-dev librsvg2-dev libxdo-dev libssl-dev build-essential \
    && rm -rf /var/lib/apt/lists/*
ARG UID=1000
RUN useradd --create-home --uid \$UID ci
RUST_EOF
    nice -n 19 docker build -q --build-arg UID=\$(id -u) -t $rtag \$ctx
    rm -rf \$ctx
  }"
  remote "mkdir -p ~/cos-ci/cargo ~/cos-ci/rust-target && docker run --rm --name cos-ci-rust \
    --cpus=1.5 --memory=3g --memory-swap=3g --cpu-shares=128 \
    --user \$(id -u):\$(id -g) -e HOME=/home/ci -e CARGO_HOME=/cargo -e CARGO_TARGET_DIR=/target \
    -e CARGO_BUILD_JOBS=2 -e RUSTUP_HOME=/usr/local/rustup \
    -v \$HOME/cos-ci/cargo:/cargo -v \$HOME/cos-ci/rust-target:/target \
    -v \$HOME/cos-ci/js/apps/desktop:/work -w /work/src-tauri $rtag sh -c '
      set -e
      cargo --version
      stub=binaries/cos-runtime-\$(rustc -vV | sed -n \"s/^host: //p\")
      mkdir -p binaries; printf \"#!/bin/sh\\nexit 0\\n\" > \$stub; chmod +x \$stub
      echo \"==> cargo check\"; nice -n 19 cargo check --all-targets --locked
      echo \"==> cargo test\"; nice -n 19 cargo test --locked
      echo RUST_CHECKS_OK'"
  exit 0
fi

# Which test suite: the backend (default) or the desktop app's Python runtime (--runtime).
SRC=backend PKG=app DIST=chief-of-staff-backend NAME=backend
if [[ "${1:-}" == "--runtime" ]]; then
  shift
  SRC=apps/desktop/runtime PKG=cos_runtime DIST=cos-runtime NAME=runtime
fi

# The tag changes when the dependencies or this script's Dockerfile change.
tag="cos-ci-$NAME:$(cat "$ROOT/$SRC/pyproject.toml" "${BASH_SOURCE[0]}" | sha256sum | cut -c1-12)"

echo "==> Copying $SRC/ to $SERVER:~/cos-ci/$NAME"
tar -C "$ROOT/$(dirname "$SRC")" --exclude='.venv' --exclude='__pycache__' --exclude='.pytest_cache' \
    --exclude='.mypy_cache' --exclude='.ruff_cache' --exclude='build' -czf - "$(basename "$SRC")" |
  remote "set -e; rm -rf ~/cos-ci/$NAME ~/cos-ci/.in; mkdir -p ~/cos-ci/.in; tar -xzf - -C ~/cos-ci/.in; mv ~/cos-ci/.in/$(basename "$SRC") ~/cos-ci/$NAME; rmdir ~/cos-ci/.in"

echo "==> Test image $tag"
remote "docker image inspect $tag >/dev/null 2>&1 && echo '    (cached)' || {
  set -e
  ctx=\$(mktemp -d)
  cp ~/cos-ci/$NAME/pyproject.toml \$ctx/
  cat > \$ctx/Dockerfile <<'EOF'
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
ARG PKG=app
ARG DIST=chief-of-staff-backend
COPY pyproject.toml /tmp/p/pyproject.toml
RUN mkdir -p /tmp/p/\$PKG && touch /tmp/p/\$PKG/__init__.py \
    && pip install '/tmp/p[dev]' && pip uninstall -y \$DIST && rm -rf /tmp/p
# initdb (embedded Postgres) refuses root and needs the uid to exist: match the server user.
ARG UID=1000
RUN useradd --create-home --uid \$UID ci
EOF
  nice -n 19 docker build -q --build-arg UID=\$(id -u) --build-arg PKG=$PKG --build-arg DIST=$DIST -t $tag \$ctx
  rm -rf \$ctx
}"

echo "==> pytest ($NAME) ${*:-}"
args=""
for a in "$@"; do args+=" $(printf '%q' "$a")"; done
remote "docker run --rm --name cos-ci-run --cpus=1.5 --memory=3g --memory-swap=3g --cpu-shares=128 \
  --user \$(id -u):\$(id -g) -e HOME=/home/ci -e TMPDIR=/tmp \
  -v \$HOME/cos-ci/$NAME:/work -w /work $tag \
  python -m pytest -q -p no:cacheprovider$args"
