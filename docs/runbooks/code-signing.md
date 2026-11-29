# Runbook: desktop code signing

Unsigned builds work for internal testing. Customers need signed builds:

- **macOS:** Gatekeeper blocks un-notarized apps downloaded from the internet.
- **Windows:** SmartScreen warns on unsigned installers.
- **Linux:** no central signing, so publish checksums.

The updater has its *own* signature (minisign key, see [desktop-release.md](desktop-release.md)). It is required whether or not the OS signing below is set up.

Every secret below is optional. The workflow detects which are present and signs what it can. Put secrets in **Settings → Secrets and variables → Actions**. Use an environment with required reviewers if you want releases gated.

## macOS: Developer ID + notarization

You need an Apple Developer Program membership (organization account) and a **Developer ID Application** certificate.

1. Create the certificate:
   - In Keychain Access, use Certificate Assistant → Request a Certificate from a CA, and save the CSR to disk.
   - In developer.apple.com, go to Certificates → **+** → *Developer ID Application* and upload the CSR.
   - Download the certificate and double-click it to install it.
2. Export it as `.p12`: in Keychain Access → My Certificates, right-click → Export, and set a strong password. Then encode it:
   ```bash
   base64 -i DeveloperID.p12 | pbcopy
   ```
3. Find the identity string:
   ```bash
   security find-identity -v -p codesigning
   ```
   It looks like `Developer ID Application: Example Corp (TEAMID1234)`.
4. Create an app-specific password for notarization: appleid.apple.com → Sign-In and Security → App-Specific Passwords.

| Secret | Value |
|---|---|
| `APPLE_CERTIFICATE` | base64 of the `.p12` |
| `APPLE_CERTIFICATE_PASSWORD` | the `.p12` export password |
| `APPLE_SIGNING_IDENTITY` | `Developer ID Application: … (TEAMID)` |
| `APPLE_ID` | Apple ID email of a team member with the Developer role |
| `APPLE_PASSWORD` | the app-specific password |
| `APPLE_TEAM_ID` | 10-character team ID |

With these set, the Tauri bundler does the rest:

- imports the certificate into a temporary keychain;
- signs the app and the sidecar with the hardened runtime and `src-tauri/Entitlements.plist`;
- submits the build for notarization and staples the ticket.

Without `APPLE_CERTIFICATE`, CI ad-hoc signs (`signingIdentity: "-"`). Those builds run on the machine that built them but are not distributable.

**Entitlements and why each is needed** (`src-tauri/Entitlements.plist`):

- `com.apple.security.automation.apple-events`: the agent's app-scripting tools. macOS still asks the user for each app.
- `cs.allow-unsigned-executable-memory` and `cs.disable-library-validation`: the PyInstaller sidecar unpacks and loads its own Python libraries at launch. Remove these once the sidecar moves to a signed onedir layout.

**Privacy permissions** can't be granted by entitlements. Users grant Accessibility and Screen Recording in System Settings. The app links straight to each pane from **Permissions → macOS permissions**, and the usage strings come from `src-tauri/Info.plist`.

To check a downloaded build:

```bash
spctl -a -vvv -t install "Chief of Staff.app"
```

```bash
codesign -dv --verbose=4 "Chief of Staff.app"
```

```bash
xcrun stapler validate "Chief of Staff.app"
```

## Windows

Pick one of the two options below. If both are configured, Azure Trusted Signing wins.

### Option A — Azure Trusted Signing (recommended)

This option has no hardware token, and SmartScreen reputation comes with the Microsoft-verified identity.

1. In Azure, create a **Trusted Signing account**, complete identity validation for the organization, and create a **certificate profile** (Public Trust).
2. Create an Entra app registration (service principal) and give it the role **Trusted Signing Certificate Profile Signer** on the account.
3. Configure:

| Kind | Name | Value |
|---|---|---|
| secret | `AZURE_CLIENT_ID` | app registration client ID |
| secret | `AZURE_CLIENT_SECRET` | client secret |
| secret | `AZURE_TENANT_ID` | tenant ID |
| variable | `AZURE_TRUSTED_SIGNING_ENDPOINT` | e.g. `https://eus.codesigning.azure.net` |
| variable | `AZURE_TRUSTED_SIGNING_ACCOUNT` | account name |
| variable | `AZURE_TRUSTED_SIGNING_PROFILE` | certificate profile name |

CI installs `trusted-signing-cli` and sets `bundle.windows.signCommand`. Tauri then signs the app, the sidecar and both installers.

### Option B — OV/EV certificate as PFX

Since June 2023, publicly trusted code-signing keys must live on hardware (HSM or token). A PFX export only works with certificates issued before then, or with a cloud HSM vendor that provides one. Prefer Option A.

| Secret | Value |
|---|---|
| `WINDOWS_CERTIFICATE` | base64 of the `.pfx` (`[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))`) |
| `WINDOWS_CERTIFICATE_PASSWORD` | PFX password |

CI imports the PFX into the runner's user certificate store and sets `bundle.windows.certificateThumbprint`. Timestamps use `http://timestamp.digicert.com` with SHA-256 (`tauri.conf.json`).

To check a build:

```powershell
Get-AuthenticodeSignature .\Chief.of.Staff_0.2.0_x64-setup.exe
```

## Linux

Linux has no OS-level signing. Each release carries `SHA256SUMS.txt`. To also sign the checksums:

```bash
gpg --armor --detach-sign SHA256SUMS.txt   # upload SHA256SUMS.txt.asc to the release
```

Publish the GPG public key on the website. Updater integrity on Linux, as on every OS, comes from the Tauri updater signature.

## All secrets and variables

| Name | Kind | Needed for |
|---|---|---|
| `TAURI_SIGNING_PRIVATE_KEY`, `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | secret | in-app updates (all OS) |
| `TAURI_UPDATER_PUBKEY`, `TAURI_UPDATER_ENDPOINT` | variable | updater config (or commit them to `tauri.conf.json`) |
| `APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD`, `APPLE_SIGNING_IDENTITY` | secret | macOS signing |
| `APPLE_ID`, `APPLE_PASSWORD`, `APPLE_TEAM_ID` | secret | macOS notarization |
| `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, `AZURE_TENANT_ID` | secret | Windows (Trusted Signing) |
| `AZURE_TRUSTED_SIGNING_ENDPOINT`, `_ACCOUNT`, `_PROFILE` | variable | Windows (Trusted Signing) |
| `WINDOWS_CERTIFICATE`, `WINDOWS_CERTIFICATE_PASSWORD` | secret | Windows (PFX alternative) |
| `RELEASES_BASE_URL`, `RELEASES_AZURE_CONTAINER` | variable | optional CDN mirror |
| `RELEASES_AZURE_STORAGE_CONNECTION_STRING` | secret | optional CDN mirror |

**Rotation:**

- Apple and Windows certificates expire every 1–3 years. Renew a month ahead and update the secrets; signed old builds keep working because they are timestamped.
- Rotating the updater key is the tricky one. Follow the procedure in desktop-release.md.
