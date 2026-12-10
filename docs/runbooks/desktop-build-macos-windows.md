# Runbook: build and publish the macOS and Windows desktop apps

The desktop app (`apps/desktop`, Tauri 2 + a PyInstaller Python sidecar) is cross-platform, but it
**cannot be cross-compiled**: each installer is built on its own OS. The repository lives on
GitLab (mtkgit), so the GitHub workflow in `.github/workflows/desktop-release.yml` does not run.
Releases are built by hand on three machines and published from the Linux PC to the server's
download page (`https://<server>/download`).

| Machine | Command | Produces |
|---|---|---|
| Mac (Apple silicon) | `scripts/build_desktop.sh https://172.16.5.123` | `.dmg` + `.app.tar.gz` (Apple silicon) |
| Mac (Intel, optional) | same | `.dmg` + `.app.tar.gz` (Intel) |
| Windows 10/11 x64 | `scripts\build_desktop.ps1 -Server https://172.16.5.123` | `-setup.exe` (NSIS), `.msi` |
| Linux x64 | `scripts/build_desktop.sh https://172.16.5.123` | `.AppImage`, `.deb` |

A Mac builds for its own CPU only. Without an Intel Mac, the download page offers Apple silicon
only, and Intel Mac users have no installer.

## Before you start

1. **Version.** Every platform builds the version in `apps/desktop/src-tauri/tauri.conf.json`
   (currently `0.5.1`). Keep it identical in `apps/desktop/package.json`, `src-tauri/Cargo.toml`,
   `src-tauri/Cargo.lock` and `runtime/cos_runtime/__init__.py`. Build all platforms from the
   **same commit**.
2. **Update signing key.** In-app updates are signed with `~/.tauri/cos-updater.key` (+ `.pub`).
   The key that signed Linux 0.5.0 was lost (2026-12-09), so **0.5.1 starts a new key**:
   - Make it **once**, on the Mac, with its first 0.5.1 build:
     `scripts/build_desktop.sh https://172.16.5.123 --new-key`. It writes `~/.tauri/cos-updater.key`
     and `.pub` (no password).
   - Back up both files right away somewhere private (a password manager or an encrypted USB
     stick). Never commit, e-mail or chat them. Losing them again means every user reinstalls.
   - Copy **both files** to each other build machine over a private channel (USB stick or `scp`)
     **before** building there, and never pass `--new-key` again:
     - macOS/Linux: `~/.tauri/cos-updater.key`, `~/.tauri/cos-updater.key.pub`, then
       `chmod 600 ~/.tauri/cos-updater.key`
     - Windows: `%USERPROFILE%\.tauri\cos-updater.key`, `%USERPROFILE%\.tauri\cos-updater.key.pub`

   Apps only accept updates signed with the key they were built with. **0.5.0 apps** (Linux)
   will offer 0.5.1 but fail to install it: those users reinstall once from the download page,
   and the 0.5.1 release notes (`apps/desktop/release-notes/0.5.1.md`, shown in that prompt) say
   so. From 0.5.1 on, updates install in the app again. Without the key a build still works,
   but that app never updates itself.
3. **Server access** (Linux PC, once): `ssh-copy-id user@172.16.5.123`, then `make deploy-check`
   with `export COS_SERVER=user@172.16.5.123`.

## macOS

One-time setup:

```bash
xcode-select --install
```

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y && source "$HOME/.cargo/env"
```

```bash
brew install node@20 python@3.12
```

(Or the nodejs.org and python.org installers. macOS's own `python3` is 3.9, which is too old. The
script finds `python3.12`/`3.11`/`3.10` itself.)

Build from the repository root:

```bash
scripts/build_desktop.sh https://172.16.5.123
```

The script also compiles the meeting-audio helper (`apps/desktop/mac-audio/main.swift` →
`cos-audio-mac`, bundled next to the runtime). It needs **Xcode 15 or newer** (the macOS 14 SDK);
the command line tools from `xcode-select --install` are enough if they are current. After the
build, run the "Mac check" in [meeting-recordings.md](meeting-recordings.md).

The first build takes 10–20 minutes. Output is in `apps/desktop/src-tauri/target/release/bundle/`:
`dmg/Chief of Staff_<version>_aarch64.dmg` and `macos/Chief of Staff_<version>_aarch64.app.tar.gz`
(+ `.sig`). The script renames Tauri's arch-less `Chief of Staff.app.tar.gz` so the release tooling
can tell Apple silicon from Intel, and runs `codesign --verify` on the app.

**Signing.** Without an Apple Developer ID the app is **ad-hoc signed**. It runs, but the first
launch is blocked. The user opens it once, then goes to **System Settings → Privacy & Security →
Open Anyway**. For a normal double-click install, sign and notarize with an Apple Developer
account (see [code-signing.md](code-signing.md)):

```bash
export APPLE_SIGNING_IDENTITY="Developer ID Application: <Company> (<TEAMID>)"
export APPLE_ID="<apple id>" APPLE_PASSWORD="<app-specific password>" APPLE_TEAM_ID="<TEAMID>"
scripts/build_desktop.sh https://172.16.5.123
```

If the build stops at the `.dmg` step with a Finder/AppleScript error, run it from Terminal on the
Mac's own screen (not over SSH) and allow Terminal to control Finder when asked.

Copy the whole `bundle` folder to the Linux PC, for example to `~/builds/mac-0.5.1/`.

## Windows

One-time setup (PowerShell as your user):

```powershell
winget install --id Git.Git -e; winget install --id OpenJS.NodeJS.LTS -e; winget install --id Python.Python.3.12 -e; winget install --id Rustlang.Rustup -e
```

```powershell
winget install --id Microsoft.VisualStudio.2022.BuildTools -e --override "--quiet --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
```

Open a new PowerShell window, then from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -Server https://172.16.5.123
```

- If the `.msi` step fails with a WiX/`light.exe` error, the VBScript feature is off (Windows 11 24H2).
  Either turn it on (Settings → System → Optional features → VBSCRIPT) or add `-NsisOnly`.
- If the build asks for the update key's password, press Enter (the key has none).
- **Signing.** Unsigned installers trigger SmartScreen ("Windows protected your PC" → More info →
  Run anyway). With a code-signing certificate in your certificate store, set
  `$env:WINDOWS_CERTIFICATE_THUMBPRINT = "<SHA-1 thumbprint>"` before building.

Output: `apps\desktop\src-tauri\target\release\bundle\nsis\` and `...\msi\`. Copy the `bundle`
folder to the Linux PC, for example to `~/builds/win-0.5.1/`.

## Without a Mac or Windows PC: GitHub Actions

`.github/workflows/desktop-installers.yml` builds the macOS (Apple silicon and Intel) and Windows
installers on GitHub's runners with the same scripts. It needs a **private** GitHub repository
with this code (the code leaves the self-hosted GitLab; decided 2026-12-10) and no secrets:

- Only the public update key goes to GitHub (`apps/desktop/updater-public-key.txt`). The private
  key stays on the Linux PC, which signs the update packages afterwards.
- The apps are not code-signed: macOS asks to confirm the first open (right-click → Open, or
  System Settings → Privacy & Security → Open Anyway), Windows SmartScreen shows "Windows
  protected your PC" (More info → Run anyway).

Steps:

1. Push: `git remote add github https://github.com/<account>/<repo>.git`, then
   `git push github main` (sign in to GitHub when git asks).
2. GitHub → the repository → **Actions** → **desktop-installers** → **Run workflow** (server
   `https://172.16.5.123`). About 20–40 minutes.
3. Download the artifacts `macos-aarch64`, `macos-x64` and `windows-x64` to the Linux PC and
   unzip each into its own folder, e.g. `~/builds/ci-0.5.1/{macos-aarch64,macos-x64,windows-x64}`.
4. Sign the update packages with the private key, then publish with the Linux build:

   ```bash
   scripts/sign_desktop_updates.sh ~/builds/ci-0.5.1
   scripts/deploy.sh release --version 0.5.1 --notes-file apps/desktop/release-notes/0.5.1.md \
     --from apps/desktop/src-tauri/target/release/bundle --from ~/builds/ci-0.5.1
   ```

Cross-building Windows on Linux (Wine + cargo-xwin) was tried and dropped: numpy, which the
recorder needs, crashes at import under Wine 10 (`ucrtbase.dll.crealf` is not implemented), so
the runtime sidecar can't be packaged there.

## Smoke test before publishing

On each OS, with the freshly built installer and no older version running (quit it from the tray):

1. Install and launch. macOS: check the Open Anyway flow (ad-hoc) or a clean launch (notarized).
2. Sign in against `https://172.16.5.123` with a test account. The workspace window opens.
3. Grant a folder under **Permissions**, run a small task, and check that it shows under **Activity**.
4. Press **Stop agent** in the tray and the shortcut (macOS ⌘⇧Esc, Windows Ctrl+Alt+Esc). Both stop
   the agent and show the notification.
5. macOS: allow Accessibility and Screen Recording when the checklist asks, then check that
   computer control works and the red banner appears.

Don't publish an installer that fails any of these.

## Publish (Linux PC)

Publish every platform for the version in one command, so the in-app updater manifest lists them
all:

```bash
export COS_SERVER=user@172.16.5.123
scripts/deploy.sh release --version 0.5.1 \
  --from apps/desktop/src-tauri/target/release/bundle \
  --from ~/builds/mac-0.5.1 --from ~/builds/win-0.5.1 \
  --notes-file apps/desktop/release-notes/0.5.1.md \
  --android apps/android/build/release/chief-of-staff-android-0.1.0.apk
```

`--android` is optional: the Android app has its own version and can also be published on its
own (see [android-app.md](android-app.md) §9).

The notes appear in the in-app update prompt and on the download page.

`deploy.sh release` keeps the server's earlier downloads for any platform you leave out, labelled
with their old version. Installers from another version found in a `--from` folder are skipped and
listed ("not built for v…"). This stops a stale installer, like the 0.4.0 `.deb` offered under
0.5.0, from being published.

Check:

```bash
curl -sk https://172.16.5.123/releases/latest.json
```

```bash
curl -sk https://172.16.5.123/releases/desktop/latest.json
```

`latest.json` should show `macos`, `windows` and `linux` with `0.5.1` URLs. The updater manifest
should list `darwin-aarch64`, `windows-x86_64` and `linux-x86_64`. If one is missing, that
platform was built without the update key.

## Rollback

Releases live in `~/cos/shared/releases/` on the server. Each version has its own folder, and
two manifests point at the current one.

1. Before publishing, keep a copy of the current manifests:
   ```bash
   ssh user@172.16.5.123 'cd ~/cos/shared/releases && cp latest.json latest.json.bak-$(date +%F) && cp desktop/latest.json desktop/latest.json.bak-$(date +%F)'
   ```
2. To roll back the download page and stop updates spreading, restore both `.bak-*` files over
   `latest.json` and `desktop/latest.json`. The old version's folder is still there, so its links
   work again at once. Apps that already updated stay on the new version (the updater only moves
   forward). Fix forward with `0.5.2`.
3. A bad build that misbehaves: use the agent kill switch and revoke the device from the web
   dashboard (**Devices**). Both work whatever the client version.
