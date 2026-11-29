#!/usr/bin/env bash
# Create a private certificate authority and an HTTPS certificate for this server (run ON the server).
#
#   bash app/scripts/server/make_certs.sh 172.16.5.123 [cos.internal.example ...]
#
# For a server without a public DNS name. Writes to ~/cos/shared/certs (or $COS_CERTS_DIR):
#   ../ca/ca.crt, ../ca/ca.key   the private CA, kept outside the directory Nginx mounts
#                (created once; ca.key never leaves the server)
#   fullchain.pem, privkey.pem   the server certificate Nginx uses (renewed on each run, 825 days)
#
# Install shared/ca/ca.crt as a trusted root on every computer that opens the site or runs the desktop
# app (docs/runbooks/deploy-to-server.md §4). If your company has its own CA or a public DNS
# name, put that certificate in fullchain.pem/privkey.pem instead and skip this script.
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: $0 <server IP or DNS name> [more names...]" >&2
  exit 2
fi
command -v openssl >/dev/null || { echo "openssl is required (sudo apt install openssl)" >&2; exit 1; }

DIR="${COS_CERTS_DIR:-$HOME/cos/shared/certs}"
CA="${COS_CA_DIR:-$(dirname "$DIR")/ca}"
mkdir -p "$DIR" "$CA"
chmod 700 "$CA"
umask 077

if [[ ! -f "$CA/ca.key" ]]; then
  openssl req -x509 -newkey rsa:3072 -sha256 -days 3650 -nodes \
    -keyout "$CA/ca.key" -out "$CA/ca.crt" \
    -subj "/CN=Chief of Staff private CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
  echo "Created a new private CA: $CA/ca.crt"
fi

SAN=""
for name in "$@"; do
  if [[ "$name" =~ ^[0-9.]+$ || "$name" == *:* ]]; then SAN+="IP:$name,"; else SAN+="DNS:$name,"; fi
done
SAN="${SAN%,}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cat >"$TMP/ext.cnf" <<EOF
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$SAN
EOF
openssl req -newkey rsa:2048 -nodes -keyout "$TMP/privkey.pem" -out "$TMP/server.csr" -subj "/CN=$1" 2>/dev/null
openssl x509 -req -in "$TMP/server.csr" -CA "$CA/ca.crt" -CAkey "$CA/ca.key" -CAcreateserial \
  -out "$TMP/server.crt" -days 825 -sha256 -extfile "$TMP/ext.cnf" 2>/dev/null
cat "$TMP/server.crt" "$CA/ca.crt" >"$DIR/fullchain.pem"
install -m 600 "$TMP/privkey.pem" "$DIR/privkey.pem"
chmod 644 "$DIR/fullchain.pem" "$CA/ca.crt"

echo "Server certificate for: $SAN"
openssl x509 -in "$DIR/fullchain.pem" -noout -enddate | sed 's/notAfter=/Valid until: /'
echo "Trust this CA on client computers: $CA/ca.crt"
echo "Restart Nginx to use it: bash ~/cos/app/scripts/server/remote.sh restart nginx"
