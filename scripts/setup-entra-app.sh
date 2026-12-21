#!/usr/bin/env bash
# Create the "AI Chief of Staff (dev)" app registration in the tenant you are logged in to with
# `az login`, add the test-profile Microsoft Graph permissions, create a client secret and write
# the IDs + secret into .env (the secret is never printed). Asks before granting admin consent.
#
# Usage: ./scripts/setup-entra-app.sh [APP_BASE_URL]     (default http://localhost:3000)
# Needs: Azure CLI (az), signed in as an admin of a TEST tenant.
set -euo pipefail

BASE_URL="${1:-http://localhost:3000}"
BASE_URL="${BASE_URL%/}"
REDIRECT="${BASE_URL}/api/v1/auth/callback"
APP_NAME="AI Chief of Staff (dev)"
GRAPH="00000003-0000-0000-c000-000000000000"   # Microsoft Graph's well-known app id
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

# In use today, then the planned set (docs/graph-permissions.md section 7, 2026-12-21). Granting
# them is safe before the features ship: the app never asks for a permission it lacks; features
# read the grant from the token and switch on by themselves (app/connectors/microsoft/permissions.py).
DELEGATED=(User.Read User.ReadBasic.All People.Read Mail.ReadWrite Mail.Send Calendars.ReadWrite
  Calendars.Read.Shared Chat.ReadWrite ChatMessage.Send Team.ReadBasic.All Channel.ReadBasic.All
  ChannelMessage.Read.All OnlineMeetings.Read OnlineMeetingTranscript.Read.All
  Presence.Read.All Tasks.ReadWrite MailboxSettings.ReadWrite Contacts.ReadWrite Chat.Create
  ChannelMessage.Send OnlineMeetings.ReadWrite Files.Read.All Sites.Read.All)
APPLICATION=(User.Read.All Presence.Read.All)

command -v az >/dev/null || { echo "Azure CLI not found. Install: curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash"; exit 1; }
TENANT_ID="$(az account show --query tenantId -o tsv)" || { echo "Run: az login --tenant <test-tenant>"; exit 1; }
TENANT_NAME="$(az account show --query tenantDefaultDomain -o tsv 2>/dev/null || echo "$TENANT_ID")"

echo "Tenant:       $TENANT_NAME ($TENANT_ID)"
echo "Redirect URI: $REDIRECT"
read -r -p "Create the app registration in THIS tenant? Use a test tenant. [y/N] " ok
[[ "$ok" =~ ^[Yy]$ ]] || exit 1

APP_ID="$(az ad app list --display-name "$APP_NAME" --query '[0].appId' -o tsv)"
if [[ -z "$APP_ID" ]]; then
  APP_ID="$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg \
    --web-redirect-uris "$REDIRECT" --query appId -o tsv)"
  echo "Created app registration $APP_ID"
else
  echo "Reusing existing app registration $APP_ID"
  az ad app update --id "$APP_ID" --web-redirect-uris "$REDIRECT" >/dev/null
fi
az ad sp show --id "$APP_ID" >/dev/null 2>&1 || az ad sp create --id "$APP_ID" >/dev/null

perms=()
for p in "${DELEGATED[@]}"; do
  id="$(az ad sp show --id "$GRAPH" --query "oauth2PermissionScopes[?value=='$p'].id | [0]" -o tsv)"
  [[ -n "$id" ]] || { echo "Unknown delegated permission $p"; exit 1; }
  perms+=("$id=Scope")
done
for p in "${APPLICATION[@]}"; do
  id="$(az ad sp show --id "$GRAPH" --query "appRoles[?value=='$p'].id | [0]" -o tsv)"
  [[ -n "$id" ]] || { echo "Unknown application permission $p"; exit 1; }
  perms+=("$id=Role")
done
az ad app permission add --id "$APP_ID" --api "$GRAPH" --api-permissions "${perms[@]}" >/dev/null
echo "Added ${#DELEGATED[@]} delegated + ${#APPLICATION[@]} application Graph permissions"

# The secret goes straight into .env via an environment variable; it is never echoed.
COS_PRESET_ENTRA_CLIENT_SECRET="$(az ad app credential reset --id "$APP_ID" --display-name dev \
  --years 1 --append --query password -o tsv)"
export COS_PRESET_ENTRA_CLIENT_SECRET
export COS_PRESET_ENTRA_TENANT_ID="$TENANT_ID" COS_PRESET_ENTRA_CLIENT_ID="$APP_ID" \
  COS_PRESET_PUBLIC_BASE_URL="$BASE_URL"
python3 "$ROOT/scripts/configure_env.py" || true
unset COS_PRESET_ENTRA_CLIENT_SECRET

read -r -p "Grant tenant-wide admin consent for these permissions now? [y/N] " consent
if [[ "$consent" =~ ^[Yy]$ ]]; then
  sleep 10   # new service principals take a few seconds to replicate
  az ad app permission admin-consent --id "$APP_ID"
  echo "Admin consent granted."
else
  echo "Skipped. Grant it later in Entra: App registrations > $APP_NAME > API permissions."
fi
echo "Done. Next: make dev-db && make migrate && make dev  (see docs/runbooks/microsoft-test-setup.md)"
