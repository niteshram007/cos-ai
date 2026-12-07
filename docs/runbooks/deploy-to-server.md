# Runbook: deploy to an on-premises server (no git)

This runbook puts the backend, the web app and the desktop download page on a single Linux
server on the company network, for example `172.16.5.123`. Code is copied from your machine
over SSH, so the server needs no git and no repository access.

| What people open | Served by |
|---|---|
| `https://<server>/`: landing page with a **Download** button for the visitor's OS | Next.js (`web`) |
| `https://<server>/app`: the web app; `/app/admin` for administrators | Next.js |
| `https://<server>/api/…`: API, WebSockets for live events and desktop devices | FastAPI (`api`), Celery (`worker`, `beat`) |
| `https://<server>/releases/…`: installers and update manifests | Nginx, from `~/cos/shared/releases` |

Everything runs in Docker (`infra/docker-compose.prod.yml`): Postgres with pgvector, Redis, API,
worker, beat, web, Nginx, plus a backup sidecar. Only ports 80 and 443 are exposed.

Server layout (all under the deploying user's home, no root-owned paths):

```
~/cos/app/              current code (replaced on every deploy)   ~/cos/app.prev/  previous code
~/cos/shared/.env.prod  settings and secrets (mode 600)
~/cos/shared/certs/     fullchain.pem + privkey.pem for Nginx
~/cos/shared/ca/        private CA, if you use make_certs.sh (never mounted into a container)
~/cos/shared/releases/  desktop installers + latest.json
```

## 1. SSH key login (once)

The deploy script uses SSH keys only and never sends a password. On your machine:

```bash
ssh-keygen -t ed25519
```

```bash
ssh-copy-id user@172.16.5.123
```

`ssh-copy-id` asks for the server password one last time. **If that password has ever been
pasted into a chat, a ticket or a document, change it now** on the server with `passwd`.

Then check:

```bash
export COS_SERVER=user@172.16.5.123
```

```bash
scripts/deploy.sh check
```

It prints the server's OS, CPU, memory, disk and Docker version. Plan for at least 4 CPU cores,
8 GB of memory (16 GB is better) and 20 GB of free disk.

## 2. Server prerequisites (once, on the server)

These need `sudo` on the server. On Ubuntu or Debian, install Docker Engine and the Compose
plugin from Docker's repository:

```bash
sudo apt-get update && sudo apt-get install -y ca-certificates curl openssl python3
```

```bash
sudo install -m 0755 -d /etc/apt/keyrings && sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc && sudo chmod a+r /etc/apt/keyrings/docker.asc
```

```bash
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list
```

```bash
sudo apt-get update && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

```bash
sudo usermod -aG docker $USER
```

Log out and back in so the group change applies. On Debian, replace `ubuntu` with `debian` in
the repository line. On RHEL/Rocky, follow Docker's instructions for that distribution.

Network:
- **Inbound:** allow 443 (and 80, which redirects to 443) from the users' network, for example
  `sudo ufw allow 80,443/tcp`.
- **Outbound:** the server needs HTTPS access to `login.microsoftonline.com`,
  `graph.microsoft.com`, `api.anthropic.com` and, if used, `api.voyageai.com`. During builds it
  also needs Docker Hub, PyPI and the npm registry. Configure Docker's proxy settings if you
  sit behind a proxy.

## 3. First deployment

**Upload the code.** From your machine, in the repository:

```bash
scripts/deploy.sh push
```

The first run uploads about 1 MB, switches `~/cos/app` to it and stops with a checklist,
because there are no settings or certificate yet. Then SSH to the server for the next two
steps.

**Settings.** Run this on the server:

```bash
python3 ~/cos/app/scripts/server/init_env.py
```

It asks for:
- `PUBLIC_BASE_URL`, for example `https://172.16.5.123`;
- the administrator email or emails (`ADMIN_EMAILS`);
- the Entra tenant ID, client ID and client secret (from
  [microsoft-test-setup.md](microsoft-test-setup.md));
- the Anthropic key, and optionally the Voyage key.

Secrets are typed hidden and are never printed. The script also:
- generates the database password, the Redis password and the token-encryption key;
- writes the settings file with mode 600;
- turns Graph webhooks off for a private address. Data then refreshes by polling every
  5 minutes, because Microsoft can't call back into the company network.

To change a value later, run the script again. It keeps every existing value as the default.

**HTTPS certificate.** Run this on the server:

```bash
bash ~/cos/app/scripts/server/make_certs.sh 172.16.5.123
```

This creates a private certificate authority in `~/cos/shared/ca/` and a certificate for the
server. You can add DNS names after the IP address. If your company issues certificates, or the
server has a DNS name with a certificate, copy that certificate to
`~/cos/shared/certs/fullchain.pem` and its key to `~/cos/shared/certs/privkey.pem` instead, and
skip this script.

**Start.** From your machine:

```bash
scripts/deploy.sh up
```

The first image build takes 5 to 15 minutes. Migrations run before the API starts. The script
waits until `https://localhost/healthz` answers on the server.

### Testing before Microsoft sign-in is set up

With `LINK_LOGIN_ENABLED=true` in `.env.prod`, the app starts without Entra settings. People
sign in with a single-use link that you generate from your machine:

```bash
scripts/deploy.sh login-link someone@company.com
```

- The link is valid for 10 minutes and works once.
- It only works for emails in `ADMIN_EMAILS` or with an active or invited entry on the Admin page.
- Each use is recorded in the audit log.

Microsoft-backed features (mail, calendar, Teams, meetings) stay empty until Entra is configured.
After that, the first Microsoft sign-in creates the person's Microsoft identity. Test data
created through a link stays with the separate local identity.

Turn links off for production: remove `LINK_LOGIN_ENABLED`, then run `scripts/deploy.sh up`.

## 4. Trust the certificate on client computers

Skip this section if you used a company or public certificate.

The private CA has to be trusted by every computer that opens the site **and** by every computer
that runs the desktop app, which uses the operating system's trust store. First copy the CA
certificate from the server:

```bash
scp user@172.16.5.123:cos/shared/ca/ca.crt ./cos-ca.crt
```

Then install it:

- **Windows:** double-click `cos-ca.crt`, choose **Install Certificate**, then **Local Machine**,
  then **Place all certificates in the following store**, and pick **Trusted Root Certification
  Authorities**. For many PCs, use Group Policy.
- **macOS:** open `cos-ca.crt` in Keychain Access, add it to the **System** keychain, open it and
  set **Trust** to **Always Trust**. For many Macs, use MDM.
- **Ubuntu or Debian:** run
  `sudo cp cos-ca.crt /usr/local/share/ca-certificates/cos-ca.crt && sudo update-ca-certificates`.
- **Firefox** keeps its own trust store. Either import the certificate under **Settings → Privacy
  & Security → Certificates**, or set `security.enterprise_roots.enabled` to true.

Keep `~/cos/shared/ca/ca.key` on the server only. Anyone who has it can impersonate any site to
the computers that trust this CA.

## 5. Microsoft Entra: sign-in redirect URI

In the Entra admin centre, open **App registrations → your app → Authentication → Web → Redirect
URIs** and add:

```
https://172.16.5.123/api/v1/auth/callback
```

It must match `PUBLIC_BASE_URL` exactly; `init_env.py` prints it. Entra accepts plain `http`
only for `localhost`, which is why the server uses HTTPS. If the portal won't accept the IP
address, give the server a DNS name instead (an internal DNS record, or a hosts-file entry on
each client). Then:
1. Reissue the certificate with that name: `make_certs.sh <name> 172.16.5.123`.
2. Set `PUBLIC_BASE_URL=https://<name>` with `init_env.py`.
3. Register `https://<name>/api/v1/auth/callback`.
4. Run `scripts/deploy.sh restart`.

Then open `https://172.16.5.123`, sign in with an administrator account, and work through
**Settings → Microsoft Graph connection checks** and **Connect Microsoft 365**.

## 6. Managing who can use the application

Only people with an access entry can sign in, on the web or in the desktop app. Everyone else
sees "This account is not authorised" after the Microsoft sign-in.

- **Bootstrap administrators** are the emails in `ADMIN_EMAILS`. They can always sign in and are
  always administrators. They can't be suspended or demoted in the web app, so you can never
  lock yourself out. Change the list with `init_env.py`, then run `scripts/deploy.sh restart`.
- **Admin page** (`/app/admin`, shown in the menu to administrators only):
  - **Add** someone by work email and role (Member or Admin). They can sign in straight away
    with that Microsoft account.
  - **Change** someone's role.
  - **Remove** an invitation that hasn't been used yet.
  - **Suspend** someone. This takes effect immediately: they are signed out of every browser
    and desktop app, all their paired devices are revoked, and their running tasks are paused.
    **Restore** lets them sign in again (they have to pair devices again).
  - **Activity** shows sign-ins, access changes and device pairing. Choose **Everything** to see
    the full audit log.
- Safeguards: you can't suspend or demote yourself, and the last remaining administrator can't
  be removed.
- `ALLOWED_USER_EMAILS` (the older environment allowlist) still works. Those people get a
  Member entry on first sign-in, which you can then manage on the Admin page.

The Microsoft side still applies too. The person must be in the tenant, and if the Entra app has
**Assignment required** turned on, they must be assigned to it.

### Desktop-only members (DESKTOP_ONLY_MEMBERS=true)

Members use Chief of Staff only through the desktop app; the website is for administrators.

- **Signing in on the desktop:** the user installs the app and signs in with their email and
  password. That one step authenticates them and pairs the computer. A pairing code from the
  website still works for accounts without a password.
- **Opening the workspace:** the app's runtime proves it is the paired device (its Ed25519
  key) and receives a one-time, 60-second link. Opening that link gives the app's workspace
  window a session bound to that device.
- **What the server refuses:** browser sessions of members can only sign in, sign out and see
  who they are. Everything else returns `403 desktop_app_required`, and the website shows them
  "Your Chief of Staff lives in the desktop app" with a download button.
- **Admins** keep full access on the website.
- **Ending access:** revoking a device on the Devices page, or suspending the user on the
  Admin page, ends that device's sessions immediately. Changing someone's role signs them out
  everywhere.

### Documents

Users upload documents in the desktop app: in a conversation (paperclip, drag and drop, or
paste) or on the **Library** page.

- **Formats:** PDF, Word (.docx), Excel (.xlsx), text, CSV, Markdown, JSON and images, up to
  `DOCUMENT_MAX_MB` (25 MB by default).
- **Storage:** files live in the `documents` Docker volume. They are covered by the volume, not
  by the Postgres backups, so back up that volume too.
- **How the agent uses them:**
  - It reads attached files directly: PDFs natively, Word and Excel as extracted text, images
    as images.
  - It can search and read the whole library in any conversation or task.
  - Tasks on the computer can save a document there with the `document_fetch` device tool.

## 7. Desktop downloads

The landing page detects the visitor's OS and offers the matching installer from
`/releases/latest.json`. Until you publish a build, it says the app isn't available yet.

1. **Build on each OS.** Installers must be built on the OS they're for. On each build machine
   (macOS, Windows, Linux), with Rust and the Tauri prerequisites installed (see
   `apps/desktop/README.md`), run:

   ```bash
   scripts/build_desktop.sh https://172.16.5.123
   ```

   (Windows: `scripts\build_desktop.ps1 -Server https://172.16.5.123`.) Step-by-step setup for
   the Mac and Windows build machines, signing and smoke tests:
   [desktop-build-macos-windows.md](desktop-build-macos-windows.md).

   This builds the runtime and the app, signs update packages with `~/.tauri/cos-updater.key`
   (copy it, with `cos-updater.key.pub`, from the machine that built the previous release; only
   the very first release creates it, with `--new-key`), and points in-app updates at the server. The output is in
   `apps/desktop/src-tauri/target/release/bundle/`. Bump `version` in
   `apps/desktop/src-tauri/tauri.conf.json` before each new release. If you set up the
   GitHub Actions workflow (`.github/workflows/desktop-release.yml`), you can download the
   release assets instead.

2. **Publish from your machine.** Put the bundle folders somewhere local and run:

   ```bash
   scripts/deploy.sh release --version 0.1.0 --from ./bundles/linux --from ./bundles/windows --from ./bundles/macos
   ```

   This copies the installers to `~/cos/shared/releases/0.1.0/` and rewrites `latest.json`.
   You can publish platforms one at a time: platforms you leave out keep their previous
   download. No rebuild or restart is needed.

3. **Signing.** Unsigned installers work, but they show warnings: Windows SmartScreen, and
   macOS Gatekeeper (right-click the app and choose **Open**). See
   [code-signing.md](code-signing.md). In-app updates are offered only for builds that have
   Tauri updater signatures (`*.sig`). The download page works without them.

When the desktop app pairs, it needs to know the server address: use `https://172.16.5.123`.

## 8. Everyday operations

Run these from your machine, with `COS_SERVER` set:

| Task | Command |
|---|---|
| Deploy the current working tree | `scripts/deploy.sh push` |
| Service health | `scripts/deploy.sh status` |
| Follow logs | `scripts/deploy.sh logs api` (or `worker`, `beat`, `web`, `nginx`) |
| Restart | `scripts/deploy.sh restart [service]` |
| Back to the previous code | `scripts/deploy.sh rollback` |
| Database backup now | `scripts/deploy.sh backup` |
| Check prerequisites | `scripts/deploy.sh doctor` |

Every deploy keeps the previous code in `~/cos/app.prev`. Database migrations are not undone by
`rollback`. Take a backup before upgrades that include migrations, and restore it if needed
([backup-restore.md](backup-restore.md)). Automatic hourly backups go to the `backups` Docker
volume.

## 9. Known limits of a private-network server

- **No real-time Graph notifications.** Microsoft can only deliver webhooks to a public HTTPS
  address. Mail, calendar and Teams refresh by polling instead, every
  `DELTA_SYNC_INTERVAL_SECONDS` (300 by default here). To get real-time updates, publish
  `/api/v1/webhooks/` through a reverse proxy or tunnel with a public certificate, then set
  `GRAPH_WEBHOOKS_ENABLED=true` and `PUBLIC_BASE_URL` to that public address.
- **Client secret instead of a certificate.** `init_env.py` sets `ENTRA_ALLOW_CLIENT_SECRET=true`
  when you enter a secret. That is fine for a test tenant. For production, switch to a
  certificate credential ([deployment.md](deployment.md)) and remove the secret.
- **Token encryption key in a file.** Without Azure Key Vault, the key-encryption key lives in
  `.env.prod`. Protect the server and its backups accordingly
  ([key-rotation.md](key-rotation.md)).
