#!/usr/bin/env bash
# Run the Chief of Staff stack on this server. Shipped with the code; deploy.sh calls it over SSH.
#
#   bash ~/cos/app/scripts/server/remote.sh <command> [service]
#
# Commands:
#   activate        switch to the code just uploaded (app.new), then build and start (deploy.sh push)
#   up              build and start (or update) every service
#   status          container states and health
#   logs [service]  follow logs (api, worker, beat, web, nginx, postgres, redis)
#   restart [svc]   restart one service, or all
#   rollback        go back to the previously deployed code and restart
#   backup          take a database backup now
#   down            stop everything (data volumes are kept)
#   doctor          check prerequisites without changing anything
#   login-link EMAIL  print a single-use sign-in link (needs LINK_LOGIN_ENABLED=true)
#   set-password [EMAIL]  set someone's sign-in password (typed hidden; needs PASSWORD_LOGIN_ENABLED)
#   reset-mfa             remove someone's two-step verification (asks for the email)
#   encrypt-documents     encrypt stored documents written before encryption at rest
#
# Layout under $COS_HOME (default ~/cos):
#   app/            current code      app.prev/   previous code (for rollback)
#   shared/.env.prod  settings (scripts/server/init_env.py)
#   shared/certs/     fullchain.pem + privkey.pem (scripts/server/make_certs.sh)
#   shared/ca/        private CA, if make_certs.sh created one (never mounted anywhere)
#   shared/releases/  desktop installers + latest.json, served at /releases/
set -euo pipefail

COS_HOME="${COS_HOME:-$HOME/cos}"
APP="$COS_HOME/app"
SHARED="$COS_HOME/shared"
PROJECT="chief-of-staff-prod"
export COS_ENV_FILE="$SHARED/.env.prod"
export COS_CERTS_DIR="$SHARED/certs"
export COS_RELEASES_DIR="$SHARED/releases"
export COS_VERSION="${COS_VERSION:-$(cat "$APP/DEPLOYED_VERSION" 2>/dev/null || echo latest)}"

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

docker_cmd() {
  if docker info >/dev/null 2>&1; then
    docker "$@"
  elif command -v sudo >/dev/null; then
    sudo --preserve-env=COS_ENV_FILE,COS_CERTS_DIR,COS_RELEASES_DIR,COS_VERSION docker "$@"
  else
    die "cannot reach Docker. Add this user to the docker group: sudo usermod -aG docker \$USER (then log in again)"
  fi
}

compose() {
  docker_cmd compose -p "$PROJECT" -f "$APP/infra/docker-compose.prod.yml" --env-file "$COS_ENV_FILE" "$@"
}

doctor() {
  local ok=1
  command -v docker >/dev/null || { echo "  ✗ Docker is not installed. See docs/runbooks/deploy-to-server.md §2"; ok=0; }
  if command -v docker >/dev/null && ! docker_cmd compose version >/dev/null 2>&1; then
    echo "  ✗ Docker Compose v2 plugin missing (sudo apt install docker-compose-plugin)"; ok=0
  fi
  [[ -f "$COS_ENV_FILE" ]] || { echo "  ✗ No settings yet: python3 $APP/scripts/server/init_env.py"; ok=0; }
  if [[ ! -f "$COS_CERTS_DIR/fullchain.pem" || ! -f "$COS_CERTS_DIR/privkey.pem" ]]; then
    echo "  ✗ No HTTPS certificate: bash $APP/scripts/server/make_certs.sh <server IP or DNS name>"; ok=0
  fi
  if [[ -f "$COS_ENV_FILE" ]] && [[ "$(stat -c %a "$COS_ENV_FILE")" != "600" ]]; then
    echo "  ! $COS_ENV_FILE should be mode 600: chmod 600 $COS_ENV_FILE"
  fi
  local free_gb
  free_gb=$(df -Pk "$COS_HOME" | awk 'NR==2 {print int($4/1048576)}')
  (( free_gb >= 10 )) || echo "  ! Only ${free_gb} GB free; images and data need about 10 GB"
  (( ok == 1 )) && echo "  ✓ Ready" || return 1
}

ensure_shared() {
  mkdir -p "$SHARED/certs" "$SHARED/releases"
  chmod 755 "$SHARED/releases"
  if [[ ! -f "$SHARED/releases/latest.json" ]]; then
    cp "$APP/apps/web/public/releases/latest.json" "$SHARED/releases/latest.json"
  fi
}

wait_healthy() {
  say "Waiting for the API to become healthy"
  for _ in $(seq 1 60); do
    if curl -fsSk --max-time 3 https://localhost/healthz >/dev/null 2>&1; then
      say "Up: $(grep -E "^PUBLIC_BASE_URL=" "$COS_ENV_FILE" | cut -d= -f2- | tr -d "'")"
      return 0
    fi
    sleep 5
  done
  compose ps
  die "the site did not answer on https://localhost/healthz within 5 minutes; check: remote.sh logs api"
}

up() {
  ensure_shared
  doctor || die "fix the items above, then run: bash $APP/scripts/server/remote.sh up"
  say "Building images (first build takes several minutes)"
  compose build
  say "Starting services (migrations run first)"
  compose up -d --remove-orphans
  # Nginx's and the backup sidecar's images never change, so compose keeps their old containers,
  # whose bind mounts (nginx config, /backup scripts) still point into the previous code folder,
  # which the next deploy deletes; `remote.sh backup` then fails with "cannot open
  # /backup/backup.sh". Recreate both every time. The sidecar takes a backup as it starts, so
  # every deploy and rollback also leaves a fresh post-deploy backup. A dump interrupted by the
  # recreate only leaves a .partial file; published backups are written atomically.
  compose up -d --no-deps --force-recreate nginx backup
  wait_healthy
  # Encrypt any document stored before encryption at rest (a no-op once all are encrypted).
  compose exec -T api python -m app.cli encrypt-documents </dev/null || say "document encryption check failed; run: remote.sh encrypt-documents"
}

cmd="${1:-status}"
case "$cmd" in
  activate)
    [[ -d "$COS_HOME/app.new" ]] || die "nothing uploaded to $COS_HOME/app.new"
    rm -rf "$COS_HOME/app.prev"
    [[ -d "$APP" ]] && mv "$APP" "$COS_HOME/app.prev"
    mv "$COS_HOME/app.new" "$APP"
    say "Code switched to $(cat "$APP/DEPLOYED_VERSION" 2>/dev/null || echo 'new upload')"
    export COS_VERSION="$(cat "$APP/DEPLOYED_VERSION" 2>/dev/null || echo latest)"
    up
    ;;
  up) up ;;
  status) compose ps ;;
  logs) compose logs -f --tail 200 ${2:+"$2"} ;;
  restart) compose restart ${2:+"$2"} ;;
  rollback)
    [[ -d "$COS_HOME/app.prev" ]] || die "no previous deployment to roll back to"
    mv "$APP" "$COS_HOME/app.failed.$(date +%s)"
    mv "$COS_HOME/app.prev" "$APP"
    export COS_VERSION="$(cat "$APP/DEPLOYED_VERSION" 2>/dev/null || echo latest)"
    say "Rolled code back to $COS_VERSION (database migrations are not undone; see docs/runbooks/backup-restore.md)"
    up
    ;;
  backup) compose exec backup /bin/sh /backup/backup.sh ;;
  down) compose down ;;
  doctor) ensure_shared; doctor ;;
  set-password)
    if [[ -n "${2:-}" ]]; then
      compose exec api python -m app.cli set-password --email "$2"
    else
      compose exec api python -m app.cli set-password
    fi
    ;;
  reset-mfa)
    # For someone who lost their authenticator and recovery codes (incl. bootstrap admins).
    compose exec api python -m app.cli reset-mfa
    ;;
  set-anthropic-key)
    # Replace the organisation's Anthropic API key. Typed hidden, never printed or put on a
    # command line; checked with Anthropic before anything changes; .env.prod is backed up first.
    read -rsp "New Anthropic API key (typing is hidden): " key; echo
    [[ "$key" == sk-ant-* ]] || die "that doesn't look like an Anthropic API key (it starts with sk-ant-)"
    say "Checking the key with Anthropic"
    printf '%s' "$key" | compose exec -T api python -c '
import sys, anthropic
try:
    anthropic.Anthropic(api_key=sys.stdin.read().strip(), max_retries=1).models.list(limit=1)
except anthropic.AuthenticationError:
    sys.exit("Anthropic refused this key: check it and try again. Nothing was changed.")
except Exception as exc:
    sys.exit(f"Could not check the key ({type(exc).__name__}). Nothing was changed.")
print("The key works.")' || die "key not changed"
    # The app sends ANTHROPIC_WORKSPACE_ID with every request. A key from another account or
    # workspace fails with "workspace not found" (2026-12-18), so check the pair too.
    clear_workspace=0
    if grep -q '^ANTHROPIC_WORKSPACE_ID=.' "$COS_ENV_FILE"; then
      if ! printf '%s' "$key" | compose exec -T api python -c '
import sys, anthropic
from app.core.config import get_settings
ws = get_settings().anthropic_workspace_id
try:
    anthropic.Anthropic(api_key=sys.stdin.read().strip(), max_retries=1,
                        default_headers={"anthropic-workspace-id": ws}).models.list(limit=1)
except anthropic.APIStatusError as exc:
    sys.exit(f"Not with the saved ANTHROPIC_WORKSPACE_ID ({exc.status_code}).")
print("The key works with the saved workspace ID.")'; then
        read -rp "The saved workspace ID belongs to another account or workspace. Clear it (the key's own workspace is used)? [y/N] " answer
        [[ "$answer" == [yY]* ]] || die "key not changed (set ANTHROPIC_WORKSPACE_ID to this key's workspace, then run this again)"
        clear_workspace=1
      fi
    fi
    backup="$COS_ENV_FILE.bak-$(date -u +%Y%m%dT%H%M%SZ)"
    cp -p "$COS_ENV_FILE" "$backup" && chmod 600 "$backup"
    printf '%s' "$key" | python3 -c '
import os, sys, tempfile
path, clear_ws, key = sys.argv[1], sys.argv[2] == "1", sys.stdin.read().strip()
lines = open(path).read().splitlines()
if clear_ws:
    lines = ["ANTHROPIC_WORKSPACE_ID=" if l.startswith("ANTHROPIC_WORKSPACE_ID=") else l for l in lines]
out = [("ANTHROPIC_API_KEY=" + key) if l.startswith("ANTHROPIC_API_KEY=") else l for l in lines]
if out == lines or not any(l.startswith("ANTHROPIC_API_KEY=") for l in lines):
    out = [l for l in out if not l.startswith("ANTHROPIC_API_KEY=")] + ["ANTHROPIC_API_KEY=" + key]
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
with os.fdopen(fd, "w") as f:
    f.write("\n".join(out) + "\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)' "$COS_ENV_FILE" "$clear_workspace"
    unset key
    say "Key saved (previous settings: $backup). Restarting the services that use it"
    export COS_VERSION="$(cat "$APP/DEPLOYED_VERSION" 2>/dev/null || echo latest)"
    compose up -d --no-build
    # Recreated containers get new addresses: nginx must be recreated too or it answers 502
    # (outage 2026-12-18). Same as `up`; compose() passes the certs and releases folders.
    compose up -d --no-deps --force-recreate nginx backup
    wait_healthy
    say "Done: the new key is in use. To undo: cp -p $backup $COS_ENV_FILE, then remote.sh up"
    ;;
  encrypt-documents) compose exec -T api python -m app.cli encrypt-documents </dev/null ;;
  login-link)
    [[ -n "${2:-}" ]] || die "usage: remote.sh login-link <email>"
    compose exec -T api python -m app.cli login-link --email "$2"
    ;;
  *) sed -n '2,20p' "$0"; exit 2 ;;
esac
