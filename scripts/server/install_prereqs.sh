#!/usr/bin/env bash
# Install what the Chief of Staff server needs (run ON the server, once, with sudo).
#
#   sudo bash ~/cos/app/scripts/server/install_prereqs.sh
#
# Ubuntu/Debian: Docker Engine + Compose plugin from Docker's apt repository, curl, openssl,
# python3; adds the invoking user to the `docker` group; opens 80/443 if ufw is active.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "run with sudo: sudo bash $0" >&2; exit 1; }
TARGET_USER="${SUDO_USER:-}"
. /etc/os-release
case "$ID" in
  ubuntu|debian) ;;
  *) echo "This script supports Ubuntu and Debian. See https://docs.docker.com/engine/install/ for $ID." >&2; exit 1 ;;
esac

echo "==> Installing base packages"
apt-get update -q
apt-get install -y -q ca-certificates curl openssl python3

if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  echo "==> Adding Docker's apt repository"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID ${VERSION_CODENAME} stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -q
  echo "==> Installing Docker Engine and Compose"
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker

if [[ -n "$TARGET_USER" ]] && ! id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx docker; then
  usermod -aG docker "$TARGET_USER"
  echo "==> Added $TARGET_USER to the docker group (takes effect on the next login)"
fi

if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  echo "==> Opened ports 80 and 443 in ufw"
fi

docker --version
docker compose version
echo "==> Done. Log out and back in (or reconnect SSH) so the docker group applies."
