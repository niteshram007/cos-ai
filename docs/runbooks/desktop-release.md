# Runbook: desktop release

Workflow: `.github/workflows/desktop-release.yml`. App: `apps/desktop` (Tauri 2 + Python sidecar).

## What a release produces

| Platform | Runner | Installers | Updater artifact |
|---|---|---|---|
| macOS Apple silicon | `macos-latest` | `.dmg` | `.app.tar.gz` + `.sig` |
| macOS Intel | `macos-15-intel` | `.dmg` | `.app.tar.gz` + `.sig` |
| Windows x64 | `windows-latest` | `-setup.exe` (NSIS), `.msi` | the installers + `.sig` |
| Linux x64 | `ubuntu-22.04` | `.AppImage`, `.deb`, `.rpm` | `.AppImage` + `.sig` |

macOS ships one build per architecture, not a universal binary: the PyInstaller sidecar is built
natively on each runner and cannot be merged with `lipo` reliably. The landing page offers
Apple silicon first with Intel as an alternate.

The `manifests` job then attaches to the draft release:

- `latest.json` — the Tauri updater manifest (`{version, notes, pub_date, platforms}`).
- `landing-latest.json` — the website manifest (`apps/web/lib/releases.ts` → `ReleaseManifest`).
- `SHA256SUMS.txt` — checksums for all installers.

Both manifests come from `scripts/make_release_manifests.py` (tests:
`make release-manifests-test`).

## One-time setup

1. **Updater signing key.** This key is separate from OS code signing and is required for in-app updates.
   ```bash
   npm run tauri -w @cos/desktop -- signer generate -w ~/.tauri/cos-desktop.key
   ```
   - Store the private key file's contents in the `TAURI_SIGNING_PRIVATE_KEY` secret and its password in `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`.
   - Store the printed public key in the `TAURI_UPDATER_PUBKEY` variable, or commit it to `plugins.updater.pubkey` in `src-tauri/tauri.conf.json`.
   - Back up the private key in the team password manager. **If you lose it, every installed app is stranded on its current version.**
2. **Updater endpoint.** Choose where clients poll, then set the `TAURI_UPDATER_ENDPOINT` variable or commit it to `plugins.updater.endpoints`:
   - **GitHub (simplest):** `https://github.com/<owner>/<repo>/releases/latest/download/latest.json`. This always points at the newest *published, non-pre-release* release. The repository must be public, or clients can't download.
   - **CDN / Azure Blob static site:** set the `RELEASES_BASE_URL` variable (for example `https://releases.example.com`), the `RELEASES_AZURE_STORAGE_CONNECTION_STRING` secret, and optionally `RELEASES_AZURE_CONTAINER` (default `$web`). The endpoint is then `https://releases.example.com/desktop/latest.json`. Installers are mirrored to `/desktop/<version>/`, and the landing manifest goes to `/releases/latest.json`.
3. **OS code signing.** See [code-signing.md](code-signing.md). The pipeline works without it, but the builds are unsigned and only suitable for internal testers.

## Cutting a release

1. Make sure `main` is green, including the `desktop / check` job on the last desktop PR.
2. Write release notes. The notes on the draft release are what users see in the update prompt; edit them on GitHub before publishing.
3. Tag and push:
   ```bash
   git tag desktop-v0.2.0 && git push origin desktop-v0.2.0
   ```
   You can also go to **Actions → desktop → Run workflow** and enter a version. This creates the `desktop-v<version>` draft and defaults to pre-release.
   - The version comes from the tag. CI writes it into the app; `tauri.conf.json` keeps `0.1.0` as a dev default.
   - A tag with a pre-release suffix (`desktop-v0.3.0-beta.1`) is marked as a pre-release.
4. Wait for the four build jobs and `manifests` to finish. Then open the draft release and check:
   - Every platform has its installers, plus `latest.json` and `landing-latest.json`.
   - The job summary lists the expected updater platforms (`darwin-aarch64`, `darwin-x86_64`, `windows-x86_64`, `linux-x86_64`). An empty list means `TAURI_SIGNING_PRIVATE_KEY` was missing.
5. Smoke test from the draft assets on at least one machine per OS:
   - The app installs and opens without a Gatekeeper or SmartScreen block (signed builds).
   - Pairing works against staging.
   - The tray **Stop agent**, the shortcut and the big Stop button all halt the agent and show the notification.
   - About → *Check for updates* finds nothing, or the previous version updates when you install the older build first.
6. **Publish** the draft. With the GitHub endpoint, clients pick it up on their next check: within 6 hours, or at launch.
7. Update the website. Copy `landing-latest.json` to `apps/web/public/releases/latest.json` and deploy. When the CDN mirror is configured, the site can read `/releases/latest.json` from there instead.

## Rings

- **Internal / beta:** pre-release tags. GitHub's `releases/latest` ignores pre-releases, so stable users never see them. Testers install them by hand from the release page. The CDN mirror skips publishing manifests for pre-releases.
- **Stable:** a normal tag. When you need a staged rollout, publish to the CDN endpoint late, or hold the GitHub release as a draft until the beta ring has run it for 48 hours.

## Rollback

The updater only moves forward. It installs any version different from the one installed, but CI only ever publishes newer manifests, so:

1. **Stop the spread.** Mark the bad release as a pre-release (or delete its `latest.json` asset). With the CDN endpoint, re-upload the previous `latest.json`. Clients that haven't updated stay put.
2. **Fix forward.** Cut `x.y.(z+1)` from the last good commit (revert, then tag). Updated clients move to it on their next check.
3. **If the app can't start at all**, the updater can't help. Point users to the landing page to reinstall the previous version; installers are kept on every release. Local data in the app data directory survives a reinstall.

The agent kill switch and the server-side device revoke (web dashboard → Devices) work whatever the client version. Use them first if a bad build misbehaves.

## Sidecar prerequisite

The Tauri bundle embeds `src-tauri/binaries/cos-runtime-<target-triple>` (`externalBin`). CI builds it on each runner with:

```bash
pip install -e "apps/desktop/runtime[build]"
python apps/desktop/runtime/build_sidecar.py
```

On Linux, `pynput` is installed with `--no-deps` (its evdev dependency needs kernel headers). If the sidecar is missing, `tauri build` fails at the `tauri-build` step with a missing `externalBin` error. Locally, run `make desktop-sidecar` first.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `A public key has been found, but no private key` | `createUpdaterArtifacts` enabled without `TAURI_SIGNING_PRIVATE_KEY`. CI only enables it when the secret exists, so check that the secret is set. |
| Updater error `signature verification failed` | The app's `pubkey` doesn't match the key that signed the build. Rotating the key needs a release signed with the *old* key that ships the *new* pubkey. |
| macOS "app is damaged" | Unsigned or not notarized build downloaded through a browser. See code-signing.md. |
| Linux AppImage won't start: `libfuse.so.2` | Install `libfuse2` (Ubuntu 22.04+: `sudo apt install libfuse2`), or use the `.deb`. |
| Duplicate draft releases | Re-running only `prepare` creates a second draft. Delete the extra draft and re-run the whole workflow. |
