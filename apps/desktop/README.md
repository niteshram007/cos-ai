# Chief of Staff — desktop app

Tauri 2 shell (`src-tauri/`, Rust) + small TypeScript UI (`ui/`) + the Python agent runtime
(`runtime/`), which ships inside the app as a sidecar binary.

```
apps/desktop
├── ui/                 local UI (Vite, no framework) — main window ("agent controls") + computer-control banner
├── src-tauri/          Rust shell: sidecar supervisor, workspace window, tray, kill-switch shortcut, deep links, updater
│   ├── binaries/       cos-runtime-<target-triple>[.exe]  ← built by runtime/build_sidecar.py (git-ignored)
│   ├── capabilities/   IPC permissions (main window only; the banner and workspace windows have none)
│   ├── Info.plist      macOS usage strings
│   └── Entitlements.plist  hardened-runtime entitlements (notarization)
└── runtime/            Python runtime (local API on 127.0.0.1, device WebSocket, tools)
```

## How the pieces talk

- The shell spawns `cos-runtime` with `COS_RUNTIME_PORT=0`, a fresh random `COS_RUNTIME_SECRET`
  and `COS_DATA_DIR`, waits for `COS_RUNTIME_READY port=<n>` on stdout, restarts it with backoff
  if it exits, and kills it on quit.
- The UI never talks to the runtime directly. It calls the `runtime_call` command; Rust checks the
  path against an allowlist, adds the bearer secret and proxies to `127.0.0.1:<port>`. The secret
  never reaches JavaScript and the runtime needs no CORS. (`runtime_info` exists too, main window
  only, for debugging.)
- Kill switch: tray → **Stop agent**, the big red button, or the global shortcut
  (macOS ⌘⇧Esc, Windows Ctrl+Alt+Esc, Linux Ctrl+Shift+Esc). It shows an "Agent stopped" notification.
- While the runtime reports `computer_control_active`, an always-on-top, click-through banner
  is shown at the top of the screen.
- Deep link `cos://pair?code=ABCD-EFGH&server=https://cos.example.com` switches the sign-in screen
  to the pairing-code form and pre-fills it (it never pairs on its own; the user still presses **Pair**).

## Sign-in and the workspace window

Regular users only use the desktop app; the website is for administrators.

**Sign in.** The first screen asks for the server URL, work email, password and a name for the
computer. The UI calls the runtime's `POST /pair-password` (`{server_url, email, password,
device_name}`), which generates the device's Ed25519 key and calls the server's
`POST /api/v1/devices/pair-password` — the same as code pairing, with email + password instead of
`code`. Credentials are stored exactly like code pairing (key in the OS keychain, device id in
`settings.json`). The password is never logged or stored, and the UI clears the field after every
attempt. Errors come back as `{"detail", "reason"}` with `reason` one of `wrong_password`,
`suspended`, `password_disabled` (the UI offers the pairing code), `rate_limited`, `unreachable`.
"Use a pairing code instead" switches to the old code form (`POST /pair`).

**Sign in with Microsoft.** The same screen has a **Sign in with Microsoft** button (loopback
redirect, RFC 8252; code in `cos_runtime/browser_signin.py`):

1. The UI calls the runtime's `POST /pair-browser` (`{server_url, device_name}`). The runtime
   starts a one-shot listener on `127.0.0.1` (OS-chosen port), makes a random `state`, and returns
   `<server>/api/v1/auth/login?next=/link-desktop?port=<port>&state=<state>`, which the UI opens in
   the system browser (`opener` plugin).
2. The person signs in with Microsoft in the browser. The server's existing callback sends them to
   the web page `/link-desktop`, which creates a pairing code for the signed-in account
   (`POST /api/v1/devices/pairing-codes`, allowed for desktop-only members) and navigates to
   `http://127.0.0.1:<port>/callback?state=…&code=…`.
3. The listener accepts the code only with the matching `state`, closes, and pairs exactly like
   `POST /pair`. The UI polls `GET /pair-browser` (`waiting`, `pairing`, `paired`, `failed` with
   a message) and opens the workspace when paired; `POST /pair-browser/cancel` ends the attempt.

The listener gives up after 10 minutes (the pairing code's lifetime), never logs the request
(it carries the code), and checks the `Host` header. It is separate from the runtime's local API,
which needs the per-launch bearer secret that a browser cannot send. The app registration's
callback must be on the **Web** platform (the server redeems the Microsoft code with its secret).

**Workspace window.** After sign-in, and at every launch on a signed-in computer, the shell opens
the `workspace` window (1200×820): the server's web app (Command chat, Memory, Tasks, documents).
The main window starts hidden; on an unpaired computer it is shown instead (the sign-in screen).
Whenever the workspace opens (after sign-in, from **Open workspace**, or at launch) the main
window hides itself, so only the workspace is on screen. If the runtime is slow to start (over
12 s), the main window appears meanwhile with a "Starting COS AI…" screen (not the controls) and
is hidden again once the workspace opens. Closing either window hides it; the app keeps running
in the tray.

**Agent controls inside the workspace.** The tray's **Agent controls** and the workspace's
Settings → This computer (`/__desktop/controls`, `/permissions`, `/activity`) open the local
screens (Home, Permissions, Activity, About) as a 400 px panel on the right of the workspace
window, with a × to close it. The panel is a second webview in that window (Tauri's `unstable`
multi-webview), labelled `workspace-controls`, loading the bundled UI with
`window.__COS_PANEL__` set. It has its own capability (`capabilities/controls.json`, granted by
webview label; no `take_pending_pair`, `open_workspace` or `runtime_info`) and can only navigate
within the bundled UI; the workspace page beside it still has no IPC. On macOS and Windows the
panel floats over the page's right edge; on Linux, where Tauri stacks a window's webviews in one
GTK box, the shell turns that box horizontal so the panel sits beside the page. Without a
workspace window (e.g. it failed to open) the controls window is shown as before.

1. The shell asks the runtime for `POST /workspace-link` (through the `runtime_call` allowlist).
2. The runtime gets a device access token (Ed25519 challenge → `/token`, cached; on `401` it
   re-authenticates and retries once) and calls `POST /api/v1/devices/{id}/session-handoff`.
   It returns `{"url", "server_url"}`; the link is pinned to the server origin the user signed in to.
   `409` = not signed in, `403` = device removed (the runtime forgets the pairing), `502` = server
   unreachable or too old.
3. The window loads the link (`WebviewUrl::External`); the server sets a device-bound session
   cookie and redirects to `/app`. The user agent is the platform's usual webview UA followed by
   ` ChiefOfStaffDesktop/<app version>`.

The workspace window shows remote content, so it has **no IPC capability**. The page talks to the
shell one way only, by navigating (a full navigation: plain link or `location.href`, not a
client-side router push) to `<server origin>/__desktop/<action>`. The shell cancels that navigation
and handles the action:

| Navigation | What the shell does |
| --- | --- |
| `/__desktop/reauth` | fetch a fresh `/workspace-link` and load it (the session expired) |
| `/__desktop/controls` | show the agent controls (main window, `#/home`) |
| `/__desktop/permissions` | main window, `#/permissions` |
| `/__desktop/activity` | main window, `#/activity` |
| `/login` on the server | treated like `reauth` (at most once every 10 s, so a broken session can't loop) |
| any other path on the server origin | allowed |
| another origin (`http(s)`, `mailto:`, `tel:`) | opened in the system browser, cancelled in the window |
| anything else (`file:`, `javascript:`, custom schemes, unknown `/__desktop/*`) | blocked |

Same-origin pop-ups (`window.open`) open in their own window with the same rules and session.
Downloads go to the Downloads folder (never overwriting) with a notification. When the runtime
reports that the computer is no longer paired (unpaired here or revoked by an administrator), the
shell closes the workspace window, clears its browsing data (the session cookie) and shows the
sign-in screen.

**Documents for tasks.** The device tool `document_fetch` (`{"document_id": "<uuid>", "folder":
null | "<granted folder>"}`, risk `draft`) downloads a document from the user's library with
`GET /api/v1/devices/documents/{id}` into the workspace folder (or a granted folder), never
overwriting (`name (1).ext`), and returns `{"path", "bytes"}`.

## Development

Prerequisites: Node 20+, Python 3.10+, Rust ≥ 1.90 and the Tauri OS dependencies.

Ubuntu 22.04 / 24.04:

```bash
sudo apt update && sudo apt install -y libwebkit2gtk-4.1-dev build-essential curl wget file \
  libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev
```

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y && source "$HOME/.cargo/env"
```

macOS: `xcode-select --install`, then rustup. Windows: Visual Studio Build Tools (C++ workload),
WebView2 (preinstalled on Windows 11), then rustup.

```bash
npm install                    # at the repo root (workspaces)
make desktop-sidecar           # builds src-tauri/binaries/cos-runtime-<triple>; needed before tauri dev/build
make desktop-dev               # tauri dev: Vite on 127.0.0.1:1420 + the Rust shell
make desktop-check             # typecheck + UI build (+ cargo check/test when Rust is installed)
make desktop-build             # local, unsigned installers in src-tauri/target/release/bundle
```

UI-only work (no Rust): `npm run dev:ui -w @cos/desktop` serves the UI, but every call needs the
Tauri IPC, so screens show "Starting the agent runtime…" in a plain browser.

The first local `cargo` build writes `src-tauri/Cargo.lock` — commit it.

## Releases and signing

Self-hosted releases (macOS, Windows and Linux built by hand and published to the server):
[docs/runbooks/desktop-build-macos-windows.md](../../docs/runbooks/desktop-build-macos-windows.md).
GitHub Actions releases: see [docs/runbooks/desktop-release.md](../../docs/runbooks/desktop-release.md) and
[docs/runbooks/code-signing.md](../../docs/runbooks/code-signing.md). The workflow is
`.github/workflows/desktop-release.yml` (tag `desktop-v<semver>`).

Before the first real release, replace the two placeholders in `src-tauri/tauri.conf.json`
(`plugins.updater.pubkey` and `plugins.updater.endpoints`), or set the repository variables
`TAURI_UPDATER_PUBKEY` / `TAURI_UPDATER_ENDPOINT`, which CI merges in at build time.

## Checking changes without reinstalling

- **Workspace (Command, Memory, Library, Tasks, Approvals):** these screens are served by the
  server, so deploy with `scripts/deploy.sh push` and reopen the workspace window. The app
  doesn't need to be rebuilt or reinstalled. Admins can also open the same screens at the
  server URL in any browser.
- **The app's own screens (sign-in, Home/Agent controls, Permissions, Activity, About):** run
  `make desktop-ui-preview` and open http://127.0.0.1:1420 in a browser. A demo runtime stands
  in for the shell and agent runtime; it is only active in Vite dev mode outside Tauri and is
  not in the installers. The page accepts these URL options:
  - `?state=signin|home|live|stopped|starting` picks the starting screen (`starting`: the
    runtime has not answered yet).
  - `?panel=1` shows the agent controls panel of the workspace window (view it ~400 px wide).
  - `?server=https://…` sets the server that "Open workspace" opens.
  - In the demo, any password except `wrong` signs in.
- **The real app from source, without installing:** `make desktop-sidecar && make desktop-dev`.
  Quit the installed app first; only one copy runs at a time.
- **After installing a new .deb:** quit the running app from the tray (Quit) before opening it
  again. Otherwise the old process stays in front.
