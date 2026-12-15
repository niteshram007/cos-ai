#!/usr/bin/env bash
# Spike gateway on the server: start it, reach it, remove it. Nothing here touches ~/cos.
#
#   spikes/coding/server.sh up       start the gateway (capped container, 127.0.0.1 only)
#   spikes/coding/server.sh tunnel   forward localhost:18089 to it (leave running)
#   spikes/coding/server.sh usage    spend so far and the last calls
#   spikes/coding/server.sh down     remove every spike container and ~/coding-spike
#
# The bearer token is generated here into ~/.cos-spike-token (mode 600) and passed over ssh
# stdin; the Anthropic key is read inside the server from the running api container and is
# never printed or stored on this machine. Use it in the probes with:
#   export ANTHROPIC_BASE_URL=http://127.0.0.1:18089 ANTHROPIC_AUTH_TOKEN="$(cat ~/.cos-spike-token)"
set -euo pipefail
SERVER="${COS_SERVER:-user@172.16.5.123}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TOKEN_FILE="$HOME/.cos-spike-token"
BUDGET="${SPIKE_BUDGET_USD:-20}"

case "${1:-}" in
up)
  [ -s "$TOKEN_FILE" ] || (umask 077; python3 -c "import secrets; print(secrets.token_urlsafe(32))" > "$TOKEN_FILE")
  scp -q "$HERE/gateway.py" "$SERVER:/tmp/cos-spike-gateway.py"
  ssh -o BatchMode=yes "$SERVER" "set -e; umask 077; mkdir -p ~/coding-spike/data; chmod 777 ~/coding-spike/data
    mv /tmp/cos-spike-gateway.py ~/coding-spike/gateway.py; chmod 644 ~/coding-spike/gateway.py
    docker rm -f cos-spike-gateway >/dev/null 2>&1 || true
    A=chief-of-staff-prod-api-1; IMG=\$(docker inspect \$A --format '{{.Config.Image}}'); T=\$(cat)
    { echo SPIKE_TOKEN=\$T; echo ANTHROPIC_API_KEY=\$(docker exec \$A printenv ANTHROPIC_API_KEY)
      echo ANTHROPIC_WORKSPACE_ID=\$(docker exec \$A printenv ANTHROPIC_WORKSPACE_ID 2>/dev/null || true)
      echo SPIKE_BUDGET_USD=$BUDGET; echo SPIKE_LOG=/data/usage.jsonl; } > ~/coding-spike/env
    docker run -d --name cos-spike-gateway --restart no --read-only --tmpfs /tmp --cpus 0.5 --memory 256m \
      --pids-limit 64 -p 127.0.0.1:18089:18089 -v \$HOME/coding-spike/gateway.py:/spike/gateway.py:ro \
      -v \$HOME/coding-spike/data:/data --env-file \$HOME/coding-spike/env -w /spike --entrypoint python \$IMG \
      -m uvicorn gateway:app --host 0.0.0.0 --port 18089 --log-level warning >/dev/null
    rm -f ~/coding-spike/env; sleep 4; curl -s localhost:18089/healthz; echo" < "$TOKEN_FILE"
  echo "Note: the spend cap counts from this start; earlier spend is in '$0 usage'." ;;
tunnel)
  exec ssh -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -N \
    -L 18089:127.0.0.1:18089 "$SERVER" ;;
usage)
  ssh -o BatchMode=yes "$SERVER" 'cat ~/coding-spike/data/usage.jsonl 2>/dev/null' | python3 -c '
import json, sys
rows = [json.loads(l) for l in sys.stdin if l.strip()]
total = sum(r.get("cost_usd", 0) for r in rows)
print(f"calls {len(rows)}, total ${total:.4f}")
for r in rows[-5:]:
    print(r.get("model") or r.get("refused_model") or r.get("refused_path"), r.get("status"), round(r.get("cost_usd", 0), 5))' ;;
down)
  ssh -o BatchMode=yes "$SERVER" 'docker rm -f cos-spike-gateway cos-spike-fake cos-spike-relay >/dev/null 2>&1 || true
    IMG=$(docker inspect chief-of-staff-prod-api-1 --format "{{.Config.Image}}")
    docker run --rm -v $HOME/coding-spike:/c --entrypoint sh $IMG -c "rm -rf /c/data/* /c/fake/* /c/relay/*" 2>/dev/null || true
    rm -rf ~/coding-spike; docker ps --format "{{.Names}}" | grep -c cos-spike || true'
  rm -f "$TOKEN_FILE"; echo "removed" ;;
*) sed -n 2,13p "$0"; exit 2 ;;
esac
