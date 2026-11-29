# Desktop agent runtime (`cos-runtime`)

The Python process that runs on the CEO's computer and executes the cloud agent's device tools.
The Tauri app ships it as a sidecar (`externalBin`), starts it, and talks to it over a local HTTP
API. The runtime itself keeps the WebSocket to the cloud (protocol: [docs/device-protocol.md](../../../docs/device-protocol.md)).

The runtime enforces its own rules even if the cloud is compromised: granted folders, per-tool
autonomy, and the **floor** (destructive tools need an approval id on every call).

## Setup

```bash
cd apps/desktop/runtime
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/playwright install chromium   # only if Chrome/Edge isn't installed
```

On **Linux**, `pynput` pulls in `evdev`, which often fails to build. It's excluded from the Linux
dependencies; install it without its dependencies (it uses `python-xlib`, which is listed):

```bash
.venv/bin/pip install --no-deps "pynput>=1.7"
```

Input control on Linux needs an X11 session (Wayland isn't supported by `pynput`/`mss`). Without a
display, the `computer` tool simply isn't advertised.

## Run

```bash
COS_RUNTIME_SECRET=$(openssl rand -hex 24) .venv/bin/cos-runtime
# → COS_RUNTIME_READY port=51234
```

| Variable | Meaning |
|---|---|
| `COS_RUNTIME_SECRET` | Bearer secret for the local API (required, 16+ chars) |
| `COS_RUNTIME_PORT` | Port on 127.0.0.1; `0` (default) picks a free one |
| `COS_DATA_DIR` | Data dir (default: platform user-data dir `ChiefOfStaff`) |
| `COS_WORKSPACE` | Workspace folder (default `~/ChiefOfStaff`) |
| `COS_EXIT_ON_STDIN_EOF=1` | Exit when stdin closes (the parent app died) |
| `COS_CREDENTIAL_BACKEND=file` | Skip the OS keyring and use the encrypted file |
| `COS_BROWSER_HEADLESS=1` | Run the agent's browser headless |
| `COS_LOG_LEVEL` | Logging level (stderr) |

The device's Ed25519 private key goes in the OS keyring (Keychain, Credential Manager, Secret
Service). If no keyring is available it falls back to a Fernet-encrypted file in the data dir and
logs a warning; the file key sits beside it, so this only protects against casual copying.

## Local API

All requests need `Authorization: Bearer $COS_RUNTIME_SECRET` and a `Host` of `127.0.0.1` or
`localhost` (DNS-rebinding guard).

| Method | Path | |
|---|---|---|
| GET | `/status` | paired, connected, halted, `computer_control_active`, version, platform |
| POST | `/pair` | `{server_url, code, device_name}` → `{device_id}` (409 if already paired) |
| POST | `/pair-password` | `{server_url, email, password, device_name}` → `{device_id}`; errors `400 {detail, reason}` (`wrong_password`, `suspended`, `password_disabled`, `rate_limited`, `error`), `502` unreachable, `409` already paired. The password is never logged or stored |
| POST | `/workspace-link` | → `{url, server_url}`: one-time workspace sign-in link (server session handoff with the device token). `409` not signed in, `403` device removed (pairing forgotten), `502` server error |
| POST | `/unpair` | forget the device and wipe the key |
| GET/PUT | `/settings` | `{workspace, granted_folders, autonomy, unhinged}`; floor tools stay `ask` |
| GET | `/tools` | tool specs plus effective autonomy |
| GET | `/activity?limit=50` | recent tool calls (redacted), 7-day retention |
| GET | `/activity/thumbnail/{id}` | PNG thumbnail of a screenshot step |
| POST | `/stop` | kill switch: abort everything, release keys, tell the cloud `stop_all` |
| POST | `/resume` | lift the halt |

## Tools

| Tool | Risk | Floor | |
|---|---|---|---|
| `fs_list` | read | | List a folder in granted folders |
| `fs_read` | read | | Read a text file (200 KB cap) |
| `fs_search` | read | | Find files by name or content |
| `fs_write` | draft | | Create or overwrite a text file |
| `fs_move` | act | | Move or rename within granted folders |
| `fs_delete` | act | yes | Move to trash; max 20 files, never a granted folder itself |
| `doc_create` | draft | | docx / pdf / md from Markdown, xlsx from rows |
| `document_fetch` | draft | | Download a library document (`document_id` UUID) into the workspace or a granted `folder`; never overwrites; 50 MB cap |
| `shell_readonly` | read | | Allowlisted read-only commands, no pipes or redirection |
| `shell_run` | act | yes | Any command; `sudo` & co. refused without approval |
| `app_open` | draft | | http(s) link, file in a granted folder, or an app by name |
| `app_script` | act | | AppleScript (macOS) / PowerShell (Windows) |
| `notify` | read | | Desktop notification |
| `clipboard_read` | act | | Read clipboard text |
| `clipboard_write` | draft | | Write clipboard text |
| `browser_open` | read | | Open a page in the agent's own browser profile |
| `browser_read` | read | | Title, URL, visible text, links |
| `browser_screenshot` | read | | PNG, max 1280 px wide |
| `browser_click` | draft | | By CSS selector or visible text |
| `browser_fill` | draft | | Never password, card, one-time-code or file fields |
| `browser_submit` | act | yes | Submit a form |
| `browser_download` | draft | | Into `<workspace>/Downloads`, 50 MB cap |
| `computer` | act | | Claude computer-use members (screenshot, clicks, type, key, scroll, zoom, …) |

Default autonomy: read and draft → `auto`, act → `ask_once` (one approval per task), floor → `ask`
(every call). `unhinged` makes every non-floor tool `auto`; tools set to `off` stay off.

`computer` screenshots are downscaled to a long edge of 1280 px (within the API's visual-token
budget) and Claude's coordinates are mapped back to OS input points, which handles HiDPI. While it
runs, and for 5 s after, `/status` reports `computer_control_active: true` so the app can show an
overlay. Stop releases every held key and mouse button.

## Checks

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check cos_runtime tests build_sidecar.py
.venv/bin/mypy cos_runtime build_sidecar.py
```

The browser test runs a real headless browser against a local page and skips itself if none is
installed.

## Build the sidecar

```bash
.venv/bin/pip install -e ".[build]"
.venv/bin/python build_sidecar.py            # → ../src-tauri/binaries/cos-runtime-<target-triple>[.exe]
.venv/bin/python build_sidecar.py --out DIR  # somewhere else
```

Build on each target OS (PyInstaller doesn't cross-compile). The target triple comes from
`rustc -vV`. Playwright's browser isn't bundled: the runtime uses installed Chrome or Edge first,
then a Playwright-downloaded Chromium.
