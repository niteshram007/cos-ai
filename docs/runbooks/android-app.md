# Android app (APK): plan, build, signing and release

Status: **milestone 1 (sign-in + workspace) and publishing (M4) are built**; recording and push
are planned below. Code: [`apps/android`](../../apps/android). Owner decisions are marked
**Decision**.

## 1. What we are building and why this way

The phone app is a **native Kotlin shell around the COS AI workspace**. It pairs the phone as a
device (`platform=android`, `kind=mobile`) and shows the web workspace in a WebView signed in with
a session bound to the phone. This is the same model as the desktop app's workspace window
(`apps/desktop/src-tauri/src/workspace.rs`), without the desktop agent: a phone offers **no device
tools** (no files, apps or computer control), and pairing sends `capabilities: {"tools": []}`.

Options weighed:

| Option | Verdict |
|---|---|
| **Tauri 2 Android target** | Little to reuse. Pairing, tokens and recording live in the desktop's Python sidecar, which can't run on Android. The Rust side is mostly desktop windowing. Tauri would still need Rust, the NDK and the SDK on the build machine. |
| **TWA / installable PWA** | Doesn't fit our server. Digital Asset Links (the TWA ownership check) needs a public domain; we have a private IP and a private CA. A TWA also can't keep a device key or record audio in the background. Without the ownership check it falls back to a browser tab with a URL bar. |
| **Native Kotlin WebView shell** (chosen) | Small: framework views only, no AndroidX, one crypto dependency. Gradle only, no NDK. It reuses the existing server APIs unchanged, and we control TLS trust, navigation, the device key, and later recording and push. |

**Agreed v1 scope:** the workspace, meeting recording upload and native notifications, delivered
as milestones:

1. **M1: sign-in and workspace.** Done in this branch.
2. **M2: meeting recording.** Phone mic, uploaded through the existing device recordings API (§6).
3. **M3: notifications.** Needs a channel decision and a backend change (§7).
4. **M4: publishing.** On the `/download` page through `scripts/build_android.sh` and
   `deploy.sh release --android` (§9). Built.

## 2. Sign-in (reuses the existing device flow)

```
phone                                   server (backend/app/api/v1/devices.py, auth.py)
  generate Ed25519 seed (on phone)
  POST /devices/pair-password  {email, password[, code], platform:android, kind:mobile, public_key}
      ← 401 "mfa_required"   → ask for the two-step code, retry with the same key
      ← 201 {device_id}
  (or POST /devices/pair {code} with a pairing code from Devices → Pair a device)

  each time the workspace opens:
  POST /devices/{id}/challenge                 ← {nonce}
  POST /devices/{id}/token  {nonce, sig("cos-device-auth:{id}:{nonce}")}  ← {access_token}
  POST /devices/{id}/session-handoff  (Bearer)  ← {url: /api/v1/auth/desktop?code=…, 60 s, single use}
  WebView loads url  → device-bound session cookie → 302 /app
```

The steps work like this:

- **Key storage.** The 32-byte Ed25519 seed is sealed with AES-256-GCM. The AES key lives in the
  Android Keystore, hardware-backed where the phone has it, and can't be exported. The sealed
  seed, device id and server URL are kept in app-private storage. Backup and device-to-device
  transfer are off (`allowBackup=false`, `data_extraction_rules.xml`), so a new phone pairs as a
  new device. Keystore Ed25519 (Android 13+ with KeyMint 2) could replace the sealing later. It
  isn't available on every phone yet.
- **Signed out.** The challenge, token or handoff step can come back with 403 or 404, or 401
  `bad signature`. That means the device was revoked or its key no longer matches. The app then
  deletes its pairing and shows sign-in.
- **Re-authentication.** The page may go to `/__desktop/reauth` or land on `/login`. The app then
  fetches a new handoff link, at most once every 10 s, the same as the desktop. The
  desktop-only actions (`controls`, `permissions`, `activity`) are blocked. The web app only shows
  them for the `ChiefOfStaffDesktop` user agent.
- **Navigation.** Navigation stays on the server origin. Other origins, `mailto:` and `tel:` open
  in the system apps. `intent:`, `file:`, `content:`, `javascript:`, `data:` and custom schemes
  are blocked. The page gets no JavaScript bridge (`NavPolicy.kt`, tested in `NavPolicyTest.kt`).

### Server change (deployed 2026-12-09)

`GET /api/v1/auth/desktop` used to redeem a handoff only when the user agent contained
`ChiefOfStaffDesktop/`. The Android WebView sends `… ChiefOfStaffMobile/<version>` instead.
It must not claim to be the desktop, or the web app would show desktop-only controls. The server
now accepts either marker:

- `APP_USER_AGENT_TOKENS` in `backend/app/api/v1/auth.py`;
- phones are audited as `mobile_handoff`;
- `test_handoff_accepts_the_android_app_but_not_a_plain_browser` in
  `backend/tests/test_desktop_access.py` checks that a plain mobile browser is still refused.

Tested on 2026-12-09 with `scripts/ci_on_server.sh`: 308 passed, 1 failed. The failure,
`test_phase3_intelligence.py::test_generate_brief_and_apis`, is unrelated: its fixture's due date
of 2026-12-03 is now in the past. It was deployed with `deploy.sh push` on 2026-12-09 as
`20261209-022058-e7be3ae-dirty`, after a database backup (`cos-20261209T022045Z.dump`). The
rollback is `deploy.sh rollback`, back to `20261208-161559-1531e78`.

**Decision:** `DESKTOP_ONLY_MEMBERS=true` lets members use the product only through a
device-bound session. With this change, a paired phone counts as such a session, because the policy
checks `session.device_id`, not the device kind. If phones should *not* count, the server must
also check `device.kind` in `client_allowed`.

## 3. TLS with the private CA (never by disabling verification)

The server's certificate comes from the private CA made by `scripts/server/make_certs.sh`.
Android apps targeting API 24+ ignore user-installed CAs, so the app carries the CA's **public**
certificate:

- At build time, `GenerateTrustConfig` (`app/build.gradle.kts`) writes
  `res/xml/network_security_config.xml`:
  - the base config trusts **system CAs only** and refuses cleartext;
  - a `domain-config` for the **`cos.serverUrl` host only** trusts the system CAs plus
    `res/raw/cos_server_ca.pem`.
- The build fails if the file contains a private key, more than one certificate, a non-CA
  certificate or an expired one.
- `HttpURLConnection` and the WebView both use this trust config. A certificate error in the
  WebView calls `handler.cancel()`, never `proceed()`, and shows an explanation.
- The certificate isn't committed. It is environment-specific and rotates. Copy it to
  `apps/android/certs/cos-ca.crt`, which is gitignored, or point `-Pcos.caCert=` at it:

  ```bash
  scp user@172.16.5.123:cos/shared/ca/ca.crt apps/android/certs/cos-ca.crt
  ```

  Check it before building. `openssl verify` must print `OK` for the live server certificate:

  ```bash
  openssl x509 -in apps/android/certs/cos-ca.crt -noout -subject -fingerprint -sha256 -ext basicConstraints
  ```

- **Server certificate renewal** (`make_certs.sh`, every 397 days) needs no new APK as long as
  the CA stays the same.
- **CA rotation** (`make_certs.sh --rotate-ca`) **needs a new APK**. Ship the APK with both CAs
  during the overlap; the trust config supports several `certificates` entries.
- **Finding (2026-12-09):** the production CA (`CN=Chief of Staff private CA`, SHA-256
  `6B:15:6A:8F:…:EA:38:06`) has **no name constraints**, though the current `make_certs.sh` adds
  them to new CAs. Because the app scopes the CA to the COS host, this doesn't widen trust on
  phones. Desktops that installed it as a system root trust it for every site, though. Consider a
  constrained CA (`--rotate-ca`) when convenient. That touches every client, so plan it.
- Before the first release, check on the test phone that the WebView honours the domain-scoped
  anchor for an **IP-address host**. If it doesn't, the build fails closed with the certificate
  message; it never connects insecurely. A DNS name for the server avoids the question.

## 4. Build

The toolchain is JDK 17 and the Android SDK (`platforms;android-36`, `build-tools;36.0.0`,
`platform-tools`). No NDK and no Node. Gradle comes from the checked-in wrapper (8.14.3,
checksum-pinned); AGP 8.13.2, Kotlin 2.2.21, minSdk 26 (Android 8), targetSdk 36.

On this dev laptop the toolchain was installed for the user only, under `~/android-toolchain`
(no sudo). The JDK came from Adoptium and the command-line tools from Google, both checksum
verified. The Linux build PC needs the same setup:

```bash
T=~/android-toolchain   # JDK in $T/jdk-17, SDK in $T/sdk
export JAVA_HOME=$T/jdk-17 ANDROID_HOME=$T/sdk PATH=$T/jdk-17/bin:$PATH
$T/sdk/cmdline-tools/latest/bin/sdkmanager --sdk_root=$T/sdk "platform-tools" "platforms;android-36" "build-tools;36.0.0"
cd apps/android
echo "sdk.dir=$T/sdk" > local.properties
./gradlew testDebugUnitTest assembleDebug
# → app/build/outputs/apk/debug/app-debug.apk  (id ai.chiefofstaff.mobile.debug, installs next to release)
```

Build settings are in `apps/android/gradle.properties`; override any of them with `-P`:

| Property | Default | Meaning |
|---|---|---|
| `cos.serverUrl` | `https://172.16.5.123` | Server the build talks to. HTTPS only; must equal the server's `PUBLIC_BASE_URL` origin. |
| `cos.caCert` | `certs/cos-ca.crt` | Private CA certificate (public part). Absent: system CAs only. |
| `cos.version` | `0.1.0` | Version; `versionCode = major*10000 + minor*100 + patch`. |
| `cos.signingProperties` | unset | Release signing (§5). |

Don't build on the production server. If a server build is ever needed, use a throwaway container
capped at 3 GB of memory, like `scripts/ci_on_server.sh` does, and only with approval.

## 5. Signing

Android only installs an update signed with the **same key** as the installed app. Losing the
keystore means every user has to uninstall and reinstall. Its password is as sensitive as the
Tauri updater key.

1. Create the keystore once, **on the Linux build PC**, outside the repo:

   ```bash
   mkdir -p ~/.cos-android && chmod 700 ~/.cos-android
   keytool -genkeypair -v -keystore ~/.cos-android/cos-release.jks -alias cos-release \
     -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=COS AI, O=Chief of Staff"
   ```

2. Back it up encrypted, in two places: the keystore file and its password, kept separately.
3. Create `~/.cos-android/signing.properties` (mode 600):

   ```
   storeFile=/home/<you>/.cos-android/cos-release.jks
   keyAlias=cos-release
   ```

   Leave the passwords out of the file and export them for the build instead:
   `COS_ANDROID_STORE_PASSWORD` (and `COS_ANDROID_KEY_PASSWORD` if it differs).
4. Build and check the release:

   ```bash
   scripts/build_android.sh    # from the repository root; or by hand:
   ./gradlew -Pcos.version=0.1.0 -Pcos.signingProperties=$HOME/.cos-android/signing.properties assembleRelease
   $ANDROID_HOME/build-tools/36.0.0/apksigner verify --print-certs app/build/outputs/apk/release/app-release.apk
   ```

   Record the signing-certificate SHA-256 here once, so testers can compare it:
   **`4a73f5b21236ca45926508155cd336ca134b8c942cc230a14b2f074817c20601`**
   (`CN=COS AI, O=Chief of Staff`, created 2026-12-10 for 0.1.0). Every later release must show
   the same value.

Without `cos.signingProperties`, `assembleRelease` produces an unsigned APK, which won't install.

## 6. M2: meeting recording (plan)

The server side already exists: the device routes under `/api/v1/devices/recordings`, used by the
desktop's `cos_runtime/recorder.py`.

- **Capture.** `AudioRecord`, 16 kHz, 16-bit PCM, **mono** (`channels: 1`; the server accepts 1
  or 2). It runs in a foreground service of type `microphone`, with a visible "Recording"
  notification and a Stop action. Permissions: `RECORD_AUDIO`, `FOREGROUND_SERVICE`,
  `FOREGROUND_SERVICE_MICROPHONE`, and `POST_NOTIFICATIONS` (Android 13+).
- **Reliability.** Every 30 s chunk is written to an encrypted spool in app-private storage first,
  using AES-GCM with a Keystore key. It is then uploaded:
  - `POST /devices/recordings` once;
  - `PUT /devices/recordings/{id}/chunks/{seq}` for each chunk (retries are harmless);
  - `POST …/complete {chunk_count}` at the end.

  Pending uploads are retried with WorkManager-style backoff, or a `JobScheduler` job since the
  app has no AndroidX, when the network returns. Respect `chunk_max_bytes` from the start
  response. 30 s of mono audio is 960 KB.
- **Consent.** Show the same recording notice the desktop shows. Recording people may need their
  consent where you are; that's a policy and legal point for the owner.
- A `409` from these routes means recordings are turned off on the server. Show that; don't
  treat it as signed out.

## 7. M3: notifications (decision needed)

Today `backend/app/intelligence/notify.py` pushes live alerts only to **`kind == "desktop"`**
devices, over the device WebSocket. A phone needs both a channel and a backend change:

| Channel | Pros | Cons |
|---|---|---|
| **A. Firebase Cloud Messaging** | Best battery and delivery, even when the app is closed. | The server needs outbound access to `fcm.googleapis.com`, a Firebase project and a service-account key; phones need Google Play services. Payloads should carry only an id; the app fetches the text over our API. |
| **B. Foreground service on the device WebSocket** | No third party. Works on a private network with no internet. Reuses `/api/v1/devices/ws` and the `notify` message. | A permanent "Connected" notification and some battery use. Some phone makers kill background services. |
| **C. Periodic check (JobScheduler, about every 15 min)** | Simple, no third party. | Alerts arrive late. Needs a device-authenticated "notifications since" endpoint. |

**Decision:** pick A if the server has internet egress and Google services are acceptable.
Otherwise pick B, optionally with C as a fallback. Either way the backend needs:

- the `notify` fan-out extended to `kind == "mobile"` (B), or an FCM sender plus a device
  push-token registration endpoint (A);
- a device-authenticated read of recent notifications.

## 8. Testing on a phone

1. On the phone, allow installing from your computer or browser (Settings → Apps → Special access
   → Install unknown apps). For the debug build: enable Developer options → USB debugging, then
   run `adb install -r app/build/outputs/apk/debug/app-debug.apk`.
2. The phone must reach `172.16.5.123` (office Wi-Fi or VPN).
3. Check each of these:
   - sign-in with password;
   - with a two-step account, the code prompt appears and a wrong code is refused;
   - a pairing code works;
   - the phone appears under **Devices** as Android or mobile;
   - the workspace loads and is usable (chat, memory, tasks, uploading a document from the phone);
   - an external link opens the browser;
   - revoking the phone under Devices makes the app return to sign-in on its next open;
   - a build *without* the CA (`-Pcos.caCert=`) refuses to connect with the certificate message.

## 9. M4: publishing on the `/download` page

Built (2026-12-10). The Android card sits next to macOS, Windows and Linux on `/download`, and a
phone's browser sees it as "Your system".

1. Build the signed release from the **committed** code (a temporary worktree of HEAD, so
   unfinished changes never ship). It runs the unit tests and checks the signature:

   ```bash
   scripts/build_android.sh                  # version from gradle.properties (cos.version)
   scripts/build_android.sh --new-keystore   # first release ever only: creates the keystore (§5)
   ```

   Output: `apps/android/build/release/chief-of-staff-android-<version>.apk`, plus the
   signing-certificate SHA-256 to record in §5.
2. Publish, alone or with desktop installers. The desktop downloads and the in-app updater
   manifest stay as they are when only the APK is published:

   ```bash
   scripts/deploy.sh release --version <desktop version> --android apps/android/build/release/chief-of-staff-android-0.1.0.apk
   ```

   It lands at `/releases/android/<version>/chief-of-staff-android-<version>.apk` with a
   `.sha256` file next to it. The page shows the APK's own version and SHA-256. Later desktop
   releases keep the Android entry unchanged (`scripts/publish_desktop_release.py --android`).
3. Phones download over HTTPS from the same server, so the phone's browser warns about the
   private CA unless `ca.crt` is installed as a user CA (Settings → Security → Encryption &
   credentials → Install a certificate → CA certificate). The app itself doesn't need the user CA
   (§3). Alternatively hand the APK over another way (MDM, a file share).
4. Later: an in-app "update available" check against `/releases/latest.json`. Android's
   same-signature rule ensures only our key can update the app.

## 10. Rollback

- **App.** Users can reinstall the previous APK. Android refuses a lower `versionCode` over a
  higher one, so uninstall first. That deletes the pairing, and the person signs in again. Revoke
  the old device entry under Devices. On the download page, re-run `deploy.sh release` with the
  previous APK.
- **Server change (§2).** `deploy.sh rollback`. Phones then fail at the handoff step, with the
  message above, and nothing else is affected.

## 11. Open items

- Decide on `DESKTOP_ONLY_MEMBERS` for phones (§2).
- Notification channel decision (§7).
- Back up the release keystore `~/.cos-android/cos-release.jks` (created 2026-12-10 on the dev
  laptop) and its password, separately (§5).
- Confirm on a real phone that the IP-host trust anchor works in the WebView (§3).
- WebView downloads: the workspace's file downloads aren't handled yet. Android's
  `DownloadManager` runs outside the app's trust config, so implement downloads in-app.
- An in-app menu (sign out, about, server), and handling `Retry-After` on 429.
