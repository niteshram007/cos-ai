#!/usr/bin/env bash
# Create a private certificate authority and an HTTPS certificate for this server (run ON the server).
#
#   bash app/scripts/server/make_certs.sh 172.16.5.123 [cos.internal.example ...]
#   bash app/scripts/server/make_certs.sh --rotate-ca 172.16.5.123 [...]   # replace the CA
#
# The CA is name-constrained to the names given when it is created: even if its key leaked, it
# could not issue a certificate any client would accept for another site (a bank, Microsoft).
# --rotate-ca keeps the old CA as ca.<date>.* and creates a new constrained one; every client
# must then trust the new ca.crt (and can remove the old one).
#
# For a server without a public DNS name. Writes to ~/cos/shared/certs (or $COS_CERTS_DIR):
#   ../ca/ca.crt, ../ca/ca.key   the private CA, kept outside the directory Nginx mounts
#                (created once; ca.key never leaves the server)
#   fullchain.pem, privkey.pem   the server certificate Nginx uses (renewed on each run, 397 days)
#
# Install shared/ca/ca.crt as a trusted root on every computer that opens the site or runs the desktop
# app (docs/runbooks/deploy-to-server.md §4). If your company has its own CA or a public DNS
# name, put that certificate in fullchain.pem/privkey.pem instead and skip this script.
set -euo pipefail

ROTATE=0
if [[ "${1:-}" == "--rotate-ca" ]]; then ROTATE=1; shift; fi
if [[ $# -lt 1 ]]; then
  echo "usage: $0 [--rotate-ca] <server IP or DNS name> [more names...]" >&2
  exit 2
fi
command -v openssl >/dev/null || { echo "openssl is required (sudo apt install openssl)" >&2; exit 1; }

DIR="${COS_CERTS_DIR:-$HOME/cos/shared/certs}"
CA="${COS_CA_DIR:-$(dirname "$DIR")/ca}"
mkdir -p "$DIR" "$CA"
chmod 700 "$CA"
umask 077

SAN=""
CONSTRAINTS=""
for name in "$@"; do
  if [[ "$name" =~ ^[0-9.]+$ ]]; then
    SAN+="IP:$name,"; CONSTRAINTS+="permitted;IP:$name/255.255.255.255,"
  elif [[ "$name" == *:* ]]; then
    SAN+="IP:$name,"; CONSTRAINTS+="permitted;IP:$name/ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,"
  else
    SAN+="DNS:$name,"; CONSTRAINTS+="permitted;DNS:$name,"
  fi
done
SAN="${SAN%,}"
CONSTRAINTS="${CONSTRAINTS%,}"

if [[ $ROTATE == 1 && -f "$CA/ca.key" ]]; then
  stamp="$(date +%Y%m%d%H%M%S)"
  mv "$CA/ca.key" "$CA/ca.$stamp.key"; mv "$CA/ca.crt" "$CA/ca.$stamp.crt"
  rm -f "$CA/ca.srl"
  echo "Previous CA kept as $CA/ca.$stamp.crt"
fi
if [[ ! -f "$CA/ca.key" ]]; then
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-384 -sha384 -days 3650 -nodes \
    -keyout "$CA/ca.key" -out "$CA/ca.crt" \
    -subj "/CN=COS AI private CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "nameConstraints=critical,$CONSTRAINTS" 2>/dev/null
  echo "Created a new private CA (valid only for: ${CONSTRAINTS//permitted;/}): $CA/ca.crt"
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cat >"$TMP/ext.cnf" <<EOF
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$SAN
EOF
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout "$TMP/privkey.pem" -out "$TMP/server.csr" -subj "/CN=$1" 2>/dev/null
openssl x509 -req -in "$TMP/server.csr" -CA "$CA/ca.crt" -CAkey "$CA/ca.key" -CAcreateserial \
  -out "$TMP/server.crt" -days 397 -sha256 -extfile "$TMP/ext.cnf" 2>/dev/null
cat "$TMP/server.crt" "$CA/ca.crt" >"$DIR/fullchain.pem"
install -m 600 "$TMP/privkey.pem" "$DIR/privkey.pem"
chmod 644 "$DIR/fullchain.pem" "$CA/ca.crt"

echo "Server certificate for: $SAN"
openssl x509 -in "$DIR/fullchain.pem" -noout -enddate | sed 's/notAfter=/Valid until: /'
echo "Trust this CA on client computers: $CA/ca.crt"
echo "Restart Nginx to use it: bash ~/cos/app/scripts/server/remote.sh restart nginx"
