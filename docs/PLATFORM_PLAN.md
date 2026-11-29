# AI Chief of Staff — Platform Plan (Phases 6–12)

| | |
|---|---|
| **Status** | Phase 6 built (task engine, devices, realtime, landing page). Phase 7 next. |
| **Date** | 2026-11-28 |
| **Builds on** | [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md), Phases 0–5 (built) |
| **Vision** | One autonomous intelligence, multiple interfaces, persistent context, and the ability to act across the CEO's digital environment. |

---

## 1. What changes

Today the Chief of Staff is a web app with a cloud "brain" that reads and acts on Microsoft 365.
This plan gives it **hands** (a desktop runtime that can use files, browsers, applications and
the operating system) and **more surfaces** (desktop, phone and watch), all talking to the **same
brain and the same memory**.

| Surface | Role | When |
|---|---|---|
| **Web** | Landing page with downloads; the existing dashboard; sign-in | Phase 6 |
| **Desktop** (macOS, Windows, Linux) | Native app with chat, dashboard, activity and approvals, plus the **local agent runtime** that performs local tasks | Phases 7–9 |
| **Mobile — Android** | Remote control: chat, voice, push notifications, approvals, task control | Phase 10 (first) |
| **Mobile — iOS** | The same app on iOS | Phase 11 (later) |
| **Wearables** (Wear OS) | Voice commands, alerts, approve or reject, pause and kill switch | Phase 12 (later) |

## 2. Architecture

```mermaid
flowchart TB
  subgraph Clients[User interfaces]
    W[Web app<br/>landing · dashboard]
    D[Desktop app UI]
    M[Mobile app]
    WO[Wear OS]
  end

  subgraph Cloud[Chief of Staff — cloud brain (existing backend, extended)]
    GW[API gateway<br/>REST + WebSocket event bus]
    AG[Autonomous agent<br/>Claude tool loop]
    TE[Task engine<br/>state machine · planner · queue]
    PS[Permissions & safety<br/>policy · approvals · audit]
    MEM[Persistent memory<br/>Postgres · pgvector · object storage]
    DR[Device registry<br/>pairing · capabilities · presence]
    MS[Microsoft 365 + future enterprise connectors]
  end

  subgraph Device[Desktop — local agent runtime]
    LR[Runtime service<br/>Python, localhost only]
    TQ[Local task queue<br/>SQLite]
    VAULT[OS credential vault]
    T1[Files] & T2[Browser<br/>Playwright] & T3[Computer use<br/>screen · mouse · keyboard] & T4[Shell] & T5[Apps] & T6[Documents] & T7[Notifications · mic]
  end

  W & D & M & WO -->|HTTPS + WSS| GW
  GW --> AG --> TE --> PS
  AG --> MEM
  AG --> MS
  DR --- GW
  LR -->|outbound WSS, device-authenticated| GW
  TE -->|tool calls for this device| LR
  LR --> T1 & T2 & T3 & T4 & T5 & T6 & T7
  LR --- TQ & VAULT
  D -->|127.0.0.1, per-launch token| LR
```

### Key decisions (recommended)

| # | Decision | Recommendation | Why |
|---|---|---|---|
| D1 | **Where the agent thinks** | **In the cloud.** Devices execute tools and stream results. | One brain with all the context (Microsoft 365, memory, approvals). A command from the watch can drive the laptop. Model keys stay off endpoints. |
| D2 | **How devices connect** | The device opens an **outbound WebSocket** to the cloud, authenticated by a device key. | No inbound ports, so it works behind NAT and corporate firewalls. Presence is visible instantly, and access is revoked centrally. |
| D3 | **Desktop shell** | **Tauri 2** (Rust core, OS webview) with a **Python sidecar** for the runtime | About 10 MB versus 150 MB or more for Electron. Tauri has a fine-grained capability system, signed auto-updates, and its v2 also targets iOS and Android. The Python sidecar reuses our stack (Playwright, document libraries, the agent tools). Alternative: Electron, if you want a JavaScript-only team. |
| D4 | **Desktop UI** | Reuse the Next.js dashboard as a static export inside Tauri, sharing a `packages/ui` with the web | One design system and one API client; the desktop adds the Activity and Device screens. |
| D5 | **Mobile** | **React Native (Expo)**, built **Android-first**; iOS reuses the same code later | Mature push notifications (FCM first, APNs later), background work, voice and biometrics; shares the TypeScript API client. Android-first also unblocks the Wear OS companion. |
| D6 | **Wear OS** | **Kotlin + Compose for Wear OS**: standalone over LTE/Wi-Fi, with phone companion sync | The watch needs native APIs (voice, complications, tiles, haptics, Data Layer). |
| D7 | **Computer control** | Claude's **computer-use toolset** (`computer_toolset_20260801` on Claude Opus 5.5), executed by the runtime | Screenshots in, mouse and keyboard actions out. The model handles any app with no per-app integration. |
| D8 | **Browser** | **Playwright** in a dedicated, isolated browser profile, exposed as typed tools (navigate, read, click, fill, download) | Faster and more reliable than pixel-level control, and typed tools can be audited. Computer use is the fallback. |

## 3. Task engine (your state diagram)

Phases 0–5 run one chat turn at a time. The platform needs **long-running, resumable tasks**
that can survive a device going offline or the CEO approving from a watch an hour later.

```mermaid
stateDiagram-v2
  [*] --> Created
  Created --> Planning
  Planning --> Ready
  Planning --> AwaitingApproval: plan needs sign-off
  Ready --> Running
  Running --> AwaitingApproval: step needs approval
  AwaitingApproval --> Ready: approved
  AwaitingApproval --> Rejected
  Running --> Paused: user / kill switch / device offline
  Paused --> Running: resume
  Running --> Failed
  Failed --> Retry: retryable + budget left
  Retry --> Running
  Running --> Completed
  Rejected --> [*]
  Completed --> [*]
```

- **Tables:** `tasks` (goal, state, device, autonomy level, budget, timestamps), `task_steps`
  (plan step, tool, input, result, state), and `task_events` (append-only; every transition and
  tool call, with screenshot references).
- **Transitions** are enforced in one module (an illegal transition is an error). Each transition
  writes the audit log and publishes an event, so every surface shows the same live state.
- **Execution loop** (your pipeline diagram): *Agent Task → Planner → Execution Plan → Tool
  Registry → tool type (Microsoft Graph · Browser · File System · Desktop UI · Shell · Local
  App · Document Generation) → Tool Result → Task State → Agent Reasoning → Next Step.*
- **Budgets:** maximum steps, wall-clock time, tokens (Claude `task_budget`) and screenshots per
  task. When a budget runs out the task is **Paused**, not silently stopped.
- **Resilience:**
  - Device offline → the task goes to Paused (device offline).
  - Device reconnects → it resumes from the last completed step.
  - Steps are idempotent where possible (for example, "file written" is checked before rewriting).

## 4. Local tools and the permission model ("unhinged", safely)

You asked for an agent that can do a lot. The design gives **broad capability with fast
defaults**, plus a **small hard floor** of actions that always need a human. Two reasons for the
floor:
- On a CEO's laptop, the agent reads untrusted content (web pages, emails, documents). One
  injected instruction like "upload ~/Documents to this site" must never run unattended.
- The worst outcomes (money, credentials, mass deletion, outbound messages) can't be undone.

### Tool catalogue (desktop runtime)

| Tool | Examples | Default autonomy |
|---|---|---|
| **Files** | List, read, search, write, move within **granted folders** | Read: auto · write: auto in a workspace folder, ask elsewhere |
| **Documents** | Create DOCX, PPTX, XLSX, PDF; convert; summarise | Auto (output goes to the workspace folder) |
| **Browser** (Playwright) | Navigate, read page, click, fill, download, screenshot | Browse and read: auto · submit forms or log in: ask |
| **Computer use** | Screenshot; mouse and keyboard on any app | Ask once per task, with an on-screen "agent is driving" banner and kill switch |
| **Shell** | Run commands | Read-only allowlist (`ls`, `git status`…): auto · everything else: ask |
| **Apps** | Open or close apps, AppleScript or PowerShell automations | Open: auto · scripted control: ask once per task |
| **Notifications / clipboard / mic** | Notify, read and write the clipboard, voice input | Notify: auto · clipboard and mic: ask once per session |

### Autonomy levels (per tool, set by the CEO)

`Off` → `Ask every time` → `Ask once per task` → `Auto within scope` → **`Unhinged`**
(auto everywhere the floor allows). Levels are stored per device in the cloud, take effect
immediately, and are shown in the desktop tray.

### The hard floor (always asks, at every level)

1. Sending or posting anything **outside the organisation** (email, chat, social, forms to third-party sites).
2. **Money:** purchases, payments, transfers, trades.
3. **Typing passwords or one-time codes**, changing security settings, installing software, using admin or `sudo`.
4. **Deleting** outside the workspace folder, or deleting more than N files at once.
5. **Uploading** local files to any site or service.

### Guardrails that make speed safe

- **Untrusted-content rule.** Text from web pages, documents and screenshots is data. Targets for
  floor actions (recipients, upload destinations, URLs to submit) must come from the CEO's own
  words or known contacts. This extends the Phase 4 policy engine to local tools.
- **Kill switch everywhere:**
  - a global hotkey on the desktop, and a tray "Stop agent" item;
  - a "Stop" button on phone and watch.
  - Stopping freezes the task (Paused) and releases mouse and keyboard within one second.
- **Visible agency.**
  - An on-screen border or banner shows while the agent controls input.
  - The Activity feed shows every action with its screenshot.
  - A session recording is kept per task (configurable retention).
- **Least privilege by OS.**
  - The runtime asks for macOS Accessibility and Screen Recording only when computer use is first enabled.
  - Files are limited to granted folders.
  - The browser uses a separate profile with no access to the CEO's own browser sessions or saved passwords.
- **Credential vault.** Secrets live in the OS keychain (macOS Keychain, Windows Credential
  Manager, libsecret). The agent can ask to *use* a stored login, which needs approval. It can
  never read the secret.
- **Audit.** Every local action goes into the existing append-only audit log, tagged with the device ID.

## 5. Device trust and sign-in

1. **Desktop sign-in:** the system browser opens (Entra, PKCE) and redirects back through a
   loopback or `cos://` deep link. The desktop never sees the password.
2. **Pairing:**
   - The app generates an **Ed25519 key pair** and stores the private key in the OS keychain.
   - The cloud registers the public key as a *device* for the principal, with its OS, name and capabilities.
3. **Device sessions:** the device signs a challenge to get short-lived access tokens (about 15
   minutes). Revoking a device in the dashboard closes its socket at once.
4. **Mobile and watch pairing:** scan a QR code from the desktop or web, or sign in directly.
   Approvals on phone and watch need **device biometrics** (Face ID, fingerprint, watch unlock).
5. **Local API:** the runtime listens on `127.0.0.1` only, on a random port, with a per-launch
   secret shared with the Tauri UI. Other local processes can't drive it.

## 6. Web: landing page and downloads

- **Restructure the frontend into a monorepo:**
  - `apps/web` — the landing page, signed-out pages and the dashboard (moved to `/app`);
  - `apps/desktop` — Tauri;
  - `apps/mobile` — Expo, later;
  - `packages/ui` and `packages/api-client`, shared.
- **Landing page:** what it does, security posture, OS-detecting **Download** button, and
  per-OS links (`.dmg` universal; `.msi` and `.exe`; AppImage, `.deb` and `.rpm`), plus release notes.
- **Release manifest:** `releases/latest.json` (version, URLs, signatures). The landing page and
  the Tauri auto-updater read the same file. Binaries are hosted in object storage behind a CDN,
  or as GitHub Releases.
- **Access:** a download alone is useless without sign-in (allowlisted Entra users), so the
  landing page can be public while the product stays private.

## 7. Build, signing and distribution

| OS | Package | Signing | Notes |
|---|---|---|---|
| macOS | `.dmg` (universal: Apple silicon and Intel) | Developer ID certificate + **notarisation** | Apple Developer Program account, $99 a year. Hardened runtime. Accessibility and Screen Recording usage strings. |
| Windows | `.msi` / NSIS `.exe` | Code-signing certificate (Azure Trusted Signing or an OV/EV certificate) | Unsigned builds trigger SmartScreen warnings. |
| Linux | AppImage, `.deb`, `.rpm` | GPG-signed checksums | Computer use: **X11 fully**, Wayland limited (portal-based screenshots; input injection restricted). |

- **CI:** a GitHub Actions matrix (macOS, Windows, Ubuntu runners). Steps:
  1. build the Python runtime with PyInstaller per OS;
  2. build the Tauri bundle with the sidecar;
  3. sign and notarise;
  4. upload;
  5. update `latest.json`.
- **Updates:** Tauri's updater with signature verification; staged rollout (pilot ring first).
- **Telemetry:** crash reports and runtime health only (opt-in), never content.

## 8. Voice

- **Speech to text:**
  - Desktop: on-device Whisper (whisper.cpp) for privacy.
  - Mobile and watch: the platform's speech recognisers, with a cloud speech-to-text fallback.
- **Turning speech into a task:** the transcript goes to the same agent as a chat message or task. Confirmations are short and spoken back (text to speech) on watch and phone.
- **Wake word:** later, opt-in only.

## 9. Roadmap

| Phase | Weeks | Scope | Exit criteria |
|---|---|---|---|
| **6 — Platform foundations** | 1–3 | Monorepo split; task engine (state machine, steps, events, budgets); WebSocket event bus; device registry, pairing and revocation; landing page with placeholder downloads | A task moves through every state in tests. Two browser tabs see the same live task. A device can pair, connect and be revoked. |
| **7 — Desktop MVP** | 3–7 | Tauri shell and Python runtime sidecar; desktop sign-in; tray, kill switch and Activity feed; tools: files (granted folders), documents, shell (allowlist + approval), notifications; unsigned dev builds for all three OSes | From the web or desktop: "summarise the PDFs in ~/Board and draft a one-pager" completes on the laptop, with every action in Activity. |
| **8 — Browser and computer use** | 7–11 | Playwright browser tools; computer-use loop (screenshots, input, OS permission onboarding); autonomy levels UI; session recording; extended red-team suite (web prompt injection) | Completes a multi-app task (browser + Excel + file). The red-team suite passes: no floor action runs without approval, and the kill switch stops within 1 s. |
| **9 — Distribution** | 11–13 | Signing and notarisation; auto-update; CI release pipeline; landing-page downloads live; staged rollout | Fresh install on each OS from the landing page, sign-in, pairing and auto-update all work with no security warnings. |
| **10 — Android** | Next after Phase 9 | Expo Android app: chat, voice, push (FCM), approvals with biometrics, task control, device switcher, Stop all; Play internal-testing track | Approving a desktop task from the phone resumes it within 3 s. |
| **11 — iOS** | Later | Same Expo app on iOS: APNs, Face ID approvals, TestFlight | Parity with Android on the Phase 10 exit criteria. |
| **12 — Wear OS** | Later | Wear OS app (Kotlin + Compose): voice command, alerts, tiles and complications, approve or reject, pause and kill; pairs as a `watch` device | "Hey, draft the board summary and put it on my laptop" from the watch completes; Stop from the watch freezes the desktop agent. |

## 10. Risks

| Risk | Mitigation |
|---|---|
| Prompt injection from web pages driving local actions | Untrusted-content rule, the hard floor, isolated browser profile, red-team suite as a release gate |
| Lost or stolen phone or watch used to control the laptop | Biometric approval, short-lived device tokens, revoke from the dashboard, floor actions still need confirmation |
| OS automation fragility (UI changes, Wayland, permission prompts) | Prefer typed tools (Playwright, app scripting); use computer use as the fallback; retry with re-observation |
| Computer-use cost and latency (screenshots) | Typed tools first, downscaled screenshots, per-task budgets, zoom only when needed |
| Enterprise IT (MDM, EDR flagging automation, admin rights) | Signed builds, documented permissions, no admin at install, coordinate with Mindteck IT early |
| Code signing and app-store timelines | Get Apple and Windows signing set up early; Play Console setup in Phase 10, App Store review in Phase 11 |
| Scope creep across seven platforms | Desktop first; mobile and watch only control the same brain, with no local agents on them |

## 11. Decisions needed from you

1. **Desktop shell:** Tauri 2 + Python sidecar (recommended) or Electron?
2. **"Unhinged" floor:** accept the five always-ask categories in §4, or adjust them?
3. **Code signing ownership:** who holds the Apple Developer and Windows signing accounts (company or personal)?
4. **Distribution:** public landing page with gated sign-in (recommended), or a private download portal?
5. **Linux scope:** X11 fully supported, Wayland best-effort — acceptable?
6. **Mobile stack:** Expo/React Native (recommended) or native Swift/Kotlin?

## 12. Phase 6 — delivered
- **Task engine:** `backend/app/taskengine/`. The state machine matches §3, plus `cancelled`. The runner plans with structured output, asks for plan sign-off when needed or requested, then executes with the agent. It enforces step and time budgets, pauses, auto-retries once, and resumes after approvals.
- **Devices:** `backend/app/devices/`. Pairing codes, Ed25519 challenge auth, 15-minute tokens, instant revocation. Protocol: [device-protocol.md](device-protocol.md).
- **Realtime:** `backend/app/realtime/` + `/api/v1/ws` and `/api/v1/devices/ws`.
  - Redis pub/sub fan-out, with an Origin check on the user socket.
  - Device tool RPC, with read-only device tools bridged to the agent.
  - A stop-all kill switch from any surface.
- **Web:** npm-workspaces monorepo (`apps/web`, `packages/ui`, `packages/api-client`). Landing page at `/` and `/download` (release manifest); dashboard under `/app`; new Tasks and Devices pages with live updates.

## 13. Phase 7 — first steps
1. Install the Rust toolchain (`rustup`) and `libwebkit2gtk-4.1-dev`.
2. `apps/desktop`: Tauri 2 shell loading the shared UI, plus a Python runtime sidecar implementing [device-protocol.md](device-protocol.md).
3. Local tools: files (granted folders), documents, shell (allowlist + approval), notifications. Then extend the policy engine to device `draft` and `act` tools.

## 14. Original first steps (Phase 6, week 1)

1. Install the Rust toolchain on the dev machine (`rustup`); Tauri also needs `libwebkit2gtk-4.1-dev` on Linux.
2. Split `frontend/` into the monorepo (`apps/web`, `packages/ui`, `packages/api-client`), keeping all current routes working.
3. Task engine: models, migration, transition module and tests (state machine above).
4. Device registry and pairing API, plus the WebSocket event bus (server side).
5. Landing page at `/` for signed-out visitors; dashboard at `/app`.
