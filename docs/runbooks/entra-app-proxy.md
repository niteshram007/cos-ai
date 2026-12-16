# Publishing COS AI through Microsoft Entra application proxy

The server (on the office network, e.g. `https://172.16.5.123`) stays private. Microsoft Entra
application proxy publishes it at an external address such as
`https://cos-<tenant>.msappproxy.net`. Browsers sign in to Entra first (pre-authentication),
then reach the app, which still asks for its own sign-in.

## 1. The browser app (Entra pre-authentication)

Entra admin center → Enterprise applications → the COS app → Application proxy:

| Setting | Value | Why |
|---|---|---|
| Internal URL | `https://172.16.5.123/` | The server's nginx. |
| External URL | `https://cos-<tenant>.msappproxy.net/` (or a custom domain) | What people open. |
| Pre-authentication | Microsoft Entra ID | Only people assigned to the app reach it. |
| Backend application timeout | **Long** (180 s) | Default is 85 s; some requests (chat while a tool runs, uploads, transcription) take longer. |
| Translate URLs in headers | Yes | Redirects that name the internal address are rewritten. |
| Translate URLs in application body | No | The app uses relative URLs. |
| Use HTTP-only cookie | Yes | |
| Validate backend TLS/SSL certificate | Off while the server uses its self-signed certificate; on once it has a certificate the connector trusts | A failed check shows as a proxy error page. |

Assign the people (or a group) who may use COS AI under Users and groups.

## 2. Paths for the desktop and phone apps, Graph and updates (passthrough)

The desktop app, the phone app, Microsoft Graph change notifications and the desktop updater
are not browsers: they cannot complete an Entra sign-in page, so behind Entra pre-authentication
every one of their requests is redirected to the sign-in page and fails. Publish these paths as
separate application proxy apps on the **same external host**, with **Pre-authentication:
Passthrough** and the same backend timeout (Long), internal and external paths identical:

| Path | Used by | Protected by the app itself |
|---|---|---|
| `/api/v1/devices/` | desktop and phone apps (pairing, device WebSocket, recordings, documents) | signed device tokens; pairing codes and passwords rate-limited and locked out |
| `/api/v1/webhooks/` | Microsoft Graph change notifications | per-subscription client state |
| `/releases/` | desktop updater, download page | public files, signed updates |

Passthrough means these paths are reachable from the internet without Entra; the app's own
checks above are what protect them. If the desktop and phone apps are only used on the office
network, skip this section and keep them pointed at the internal address.

## 3. Server settings (`.env.prod`)

```
PUBLIC_BASE_URL=https://cos-<tenant>.msappproxy.net
ADDITIONAL_ORIGINS=https://172.16.5.123
```

- `PUBLIC_BASE_URL` is used for links, the Microsoft sign-in redirect and Graph notifications,
  so it is the external address. Register `<PUBLIC_BASE_URL>/api/v1/auth/callback` as a redirect
  URI on the COS app registration (the app the backend signs in with, not the proxy app).
- `ADDITIONAL_ORIGINS` lets the web app keep working when opened at the internal address too.
  Without it, password sign-in from that address is refused ("cross-site sign-in refused") and
  live updates do not connect.
- Then `scripts/deploy.sh restart api`.

## 4. Real client addresses (optional)

nginx sees every request arrive from the application proxy connector, so per-address rate
limits and the addresses in the audit log are the connector's. The connector sends the browser's
address in `X-Forwarded-For`; to use it, add to the `http` block of
`infra/nginx/nginx.prod.conf`, with the connector machine's address:

```
set_real_ip_from <connector-ip>;
real_ip_header X-Forwarded-For;
```

Only add addresses of machines you run: anything listed there can claim any client address.

## What the app does about the proxy

- **Expired Entra sign-in.** Entra's sign-in for the site expires from time to time. The web
  app's background requests are then redirected to `login.microsoftonline.com`, which the browser
  refuses, so they fail. The app checks for that redirect and reloads the page (at most once a
  minute), letting Entra renew the sign-in, usually without asking.
- **Idle requests.** Chat replies send a keepalive every 15 s while the agent works, so the
  proxy does not cut them off.

## Checking it

1. Open the external address in a private window: Entra sign-in, then the COS AI sign-in.
2. Sign in, open Command, ask a question: the answer streams.
3. Devices page: the status dots update without reloading (live updates connected).
4. Leave the tab open past the Entra session lifetime, then use it: one automatic reload, then it
   works.

## Microsoft 365 sign-in for the app itself

This is separate from the proxy's pre-authentication. It is what makes "Sign in with Microsoft"
work and lets the app read and act on mail, calendar and Teams.

- **App registration:** a Web redirect URI `https://<PUBLIC_BASE_URL>/api/v1/auth/callback`,
  the delegated permissions in `GRAPH_DELEGATED_SCOPES`, and **Grant admin consent** (see
  [graph-permissions.md](../graph-permissions.md)).
- **Server settings:** `ENTRA_TENANT_ID` and `ENTRA_CLIENT_ID` in `.env.prod`. Set the secret
  with `python3 ~/cos/app/scripts/server/set_secret.py ENTRA_CLIENT_SECRET` (hidden input; it
  also sets `ENTRA_ALLOW_CLIENT_SECRET=true`). Paste the secret's **Value**, not its Secret ID (a
  GUID). Never paste it at a shell prompt or in chat.
- **Check the credentials before restarting:** request a client-credentials token from
  `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`. `AADSTS7000215` means the
  secret is not one of that app's secrets (often: copied from another registration).
- **Apply:** recreate `api`, `worker` and `beat`, **then restart nginx**. Nginx resolves the API's
  container address once at start, so it answers 502 until it is restarted.
  `remote.sh up` does both.
- **Secret expiry:** sign-in with Microsoft stops when the secret expires. Create the next one
  before then and set it the same way. A certificate (`ENTRA_CLIENT_CERT_PATH`) avoids this and
  is preferred.

### Change log

- **2026-12-16:** Microsoft sign-in turned on in production: tenant `2829b59c-…`, app
  registration `106e0019-…` (display name `https://cos.mindteck.com/`), client secret set on
  the server. Settings backup: `~/cos/shared/.env.prod.bak-20261216-entra`. Recreating the API
  without restarting nginx gave about 55 s of 502s (12:18:30–12:19:23 UTC). Only the desktop
  app's reconnects and health checks were affected, and the desktop reconnected by itself.
  Rollback: copy the backup over `.env.prod`, recreate `api worker beat`, restart nginx.
- **2026-12-16 (code):** desktop "Sign in with Microsoft" button: the runtime's
  loopback listener (`cos_runtime/browser_signin.py`), the web page `/link-desktop`, and the
  sign-in screen. The
  app registration's callback must be on the **Web** platform; on "Mobile and desktop
  applications" Microsoft rejects the code exchange with `AADSTS700025`.
- **2026-12-16, 15:55 UTC:** deployed release `20261216-155505-6f49a44` (branch
  `release/2026-12-16-entra-signin`): the proxy fixes above, the sync guard, `/link-desktop`,
  plus the earlier undeployed `1e986be` (migration **0020**: adds `mind_beliefs` and columns on
  `thoughts` and `situations`) and `d7e3a6b` (desktop only). Deployed from a clean worktree.
  Before: `20261214-113242-f515258`, migration 0019. Backup taken first and copied to
  `~/cos/shared/predeploy-20261216/` (`cos-20261216T155447Z.dump`, checksum checked), with both
  release manifests. Checked after: health, sign-in methods, Microsoft login redirect,
  `/link-desktop`, migration 0020, no errors or 5xx in api, worker, beat and nginx.
  Tests on the release commit: backend 364 passed, 1 known failure (expired fixture date in
  `test_generate_brief_and_apis`); runtime 170 passed; web and desktop type checks, web lint and
  production build clean.
  Rollback: `scripts/deploy.sh rollback` (back to f515258; 0020 can stay, the old code ignores
  it). Restore the dump only if data is damaged (`docs/runbooks/backup-restore.md`).
- **2026-12-16, 16:00 UTC:** published desktop **0.5.2** for Linux (`.deb` and AppImage, signed
  updates from `https://cos.mindteck.com`). macOS and Windows have no downloads yet; Android stays
  0.1.1. Rollback: copy `latest.json.bak` and `desktop-latest.json.bak` from
  `~/cos/shared/predeploy-20261216/` back to `~/cos/shared/releases/latest.json` and
  `releases/desktop/latest.json`.
- **2026-12-16:** the desktop app on the release build PC ("My Linux computer", device
  `702ac638-…`) gets 401 "bad signature" since the deploy. Not caused by the deploy: a local test
  runtime, run with its own `COS_DATA_DIR` but the OS keyring, saved its test key over the
  installed app's key (the keyring entry `ChiefOfStaff/device_private_key` is shared by every
  runtime on the computer). The old key can't be recovered: sign that computer in again, then
  remove the old device in Devices. Test runtimes must set `COS_CREDENTIAL_BACKEND=file`.
