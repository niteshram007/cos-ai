#!/usr/bin/env bash
# Deploy Chief of Staff to a Linux server over SSH (no git needed on the server).
#
#   export COS_SERVER=user@172.16.5.123
#   scripts/deploy.sh check                      verify SSH key login and server prerequisites
#   scripts/deploy.sh push                       upload this working tree, build and start
#   scripts/deploy.sh release --version 0.1.0 [--from <dir> ...] [--android <apk>] [--notes-file F]
#                                                publish desktop installers to the download page
#   scripts/deploy.sh status | logs [svc] | restart [svc] | rollback | backup
#   scripts/deploy.sh login-link <email>          single-use sign-in link (LINK_LOGIN_ENABLED)
#   scripts/deploy.sh set-password [email]        set a sign-in password (asks; typed hidden)
#   scripts/deploy.sh reset-mfa                   remove someone's two-step verification (asks)
#   scripts/deploy.sh set-anthropic-key           replace the organisation's Anthropic API key (asks; typed hidden)
#
# SSH runs with BatchMode, so it never asks for a password: set up key login first
# (docs/runbooks/deploy-to-server.md §1). Server-side commands that need Docker may ask for
# your sudo password in your own terminal if your user is not in the docker group.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER="${COS_SERVER:-}"
REMOTE="${COS_REMOTE_DIR:-cos}"   # relative to the remote user's home
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30)

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

[[ -n "$SERVER" ]] || die "set COS_SERVER, e.g. export COS_SERVER=user@172.16.5.123"

remote() { ssh "${SSH_OPTS[@]}" "$SERVER" "$@"; }
remote_tty() { ssh -t "${SSH_OPTS[@]}" "$SERVER" "$@"; }
remote_sh() { remote_tty "COS_HOME=\$HOME/$REMOTE bash \$HOME/$REMOTE/app/scripts/server/remote.sh $*"; }

check_ssh() {
  if ! remote true 2>/dev/null; then
    cat >&2 <<EOF
Cannot log in to $SERVER with an SSH key (password login is deliberately not used).
Set it up once from this machine:
  ssh-keygen -t ed25519            # skip if ~/.ssh/id_ed25519 exists
  ssh-copy-id $SERVER              # asks for the server password one last time
Then run: scripts/deploy.sh check
EOF
    exit 1
  fi
}

EXCLUDES=(
  --exclude=.git --exclude=node_modules --exclude=.venv --exclude=venv --exclude=.next
  --exclude=__pycache__ --exclude=.pytest_cache --exclude=.ruff_cache --exclude=.mypy_cache
  --exclude='*.tsbuildinfo' --exclude=.dev-logs --exclude=.env --exclude='.env.*'
  --exclude='*.pem' --exclude='*.key' --exclude=target
  --exclude=./apps/desktop/dist --exclude=./apps/desktop/runtime/build
  --exclude='./apps/desktop/src-tauri/binaries/cos-runtime*'
  --exclude=./build --exclude=./releases --exclude=./.claude
)

version_stamp() {
  local v
  v="$(git -C "$ROOT" describe --always --dirty 2>/dev/null || echo nogit)"
  echo "$(date -u +%Y%m%d-%H%M%S)-$v"
}

cmd="${1:-}"
shift || true
case "$cmd" in
  check)
    check_ssh
    say "SSH key login works"
    remote 'echo "    host: $(hostname)  $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")  $(uname -m)";
            echo "    cpu: $(nproc)  memory: $(free -g 2>/dev/null | awk "/Mem:/ {print \$2\" GB\"}")  free disk: $(df -h ~ | awk "NR==2 {print \$4}")";
            command -v docker >/dev/null && echo "    $(docker --version)" || echo "    docker: not installed";
            (docker compose version 2>/dev/null || sudo -n docker compose version 2>/dev/null) | sed "s/^/    /" || true;
            command -v curl >/dev/null || echo "    curl: not installed (needed for health checks)"'
    if remote "test -f \$HOME/$REMOTE/app/scripts/server/remote.sh"; then
      remote_sh doctor || true
    else
      say "Nothing deployed yet. Next: scripts/deploy.sh push"
    fi
    ;;

  push)
    check_ssh
    stamp="$(version_stamp)"
    say "Uploading $ROOT ($stamp) to $SERVER:~/$REMOTE/app.new"
    printf '%s\n' "$stamp" >"$ROOT/DEPLOYED_VERSION"
    trap 'rm -f "$ROOT/DEPLOYED_VERSION"' EXIT
    tar -C "$ROOT" "${EXCLUDES[@]}" -czf - . |
      remote "set -e; mkdir -p \$HOME/$REMOTE/shared; rm -rf \$HOME/$REMOTE/app.new; mkdir -p \$HOME/$REMOTE/app.new; tar -xzf - -C \$HOME/$REMOTE/app.new"
    say "Uploaded. Activating on the server"
    remote_tty "COS_HOME=\$HOME/$REMOTE bash \$HOME/$REMOTE/app.new/scripts/server/remote.sh activate"
    ;;

  release)
    check_ssh
    version="" ; froms=() ; notes=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --version) version="$2"; shift 2 ;;
        --from) froms+=(--from "$2"); shift 2 ;;
        --notes-file) notes=(--notes-file "$2"); shift 2 ;;
        --android) froms+=(--android "$2"); shift 2 ;;
        *) die "unknown option $1" ;;
      esac
    done
    [[ -n "$version" && ${#froms[@]} -gt 0 ]] || die "usage: deploy.sh release --version X [--from DIR ...] [--android APK] [--notes-file F]"
    public_url="$(remote "grep -E '^PUBLIC_BASE_URL=' \$HOME/$REMOTE/shared/.env.prod | cut -d= -f2- | tr -d \"'\"")"
    [[ -n "$public_url" ]] || die "the server has no PUBLIC_BASE_URL yet; run init_env.py there first"
    stage="$(mktemp -d)"
    trap 'rm -rf "$stage"' EXIT
    remote "cat \$HOME/$REMOTE/shared/releases/latest.json 2>/dev/null" >"$stage/previous.json" || true
    remote "cat \$HOME/$REMOTE/shared/releases/desktop/latest.json 2>/dev/null" >"$stage/previous-updater.json" || true
    python3 "$ROOT/scripts/publish_desktop_release.py" --version "$version" "${froms[@]}" "${notes[@]}" \
      --public-url "$public_url" --out "$stage/out" \
      --previous "$stage/previous.json" --previous-updater "$stage/previous-updater.json"
    say "Uploading to $SERVER:~/$REMOTE/shared/releases"
    tar -C "$stage/out" -czf - . |
      remote "set -e; umask 022; mkdir -p \$HOME/$REMOTE/shared/releases; tar -xzf - --no-same-owner -C \$HOME/$REMOTE/shared/releases; chmod -R a+rX \$HOME/$REMOTE/shared/releases"
    say "Published. The download page at $public_url now offers v${version#v}."
    ;;

  status|logs|restart|rollback|backup|down|doctor|up|login-link|set-password|reset-mfa|encrypt-documents|set-anthropic-key)
    check_ssh
    remote_sh "$cmd" "$@"
    ;;

  *)
    sed -n '2,16p' "$0"
    exit 2
    ;;
esac
