# Microsoft 365 test setup

Follow this page once to connect the app to a **test** Microsoft 365 tenant and run it on your
machine. Allow about an hour for the first run, most of it in the Microsoft admin portals.

> **Use test accounts, not the real CEO mailbox.** The assistant can draft and (after approval)
> send email, accept meetings and post in Teams. Test everything with a test "CEO" user first.
> Never paste secrets (client secret, API keys) into chat tools; type them only into
> `scripts/configure_env.py` or the portals.

---

## 1. Pick a test tenant

You need a Microsoft 365 tenant where **you are a Global Administrator** (admin consent is
required for several permissions). In order of preference:

| Option | Notes |
|---|---|
| **Microsoft 365 Developer Program sandbox** | Free and renewable, with sample users and data. Eligibility has narrowed (often tied to Visual Studio subscriptions); check at developer.microsoft.com/microsoft-365/dev-program. |
| **Microsoft 365 Business Standard trial** | A one-month trial with Exchange, Teams and meeting transcription. Create a new tenant (e.g. `yourcompany-cos-test.onmicrosoft.com`), not your company tenant. |
| **Company tenant + test users** | Only with your IT/M365 admin. They grant consent and should restrict the app to the test users (graph-permissions.md §3–4). |

## 2. Create test users and some data

In the **Microsoft 365 admin center → Users → Active users**, create three licensed users:

| User | Role in tests |
|---|---|
| `ceo.test@<tenant>` | The "CEO" who signs in to the app |
| `cfo.test@<tenant>` | An internal colleague |
| `ea.test@<tenant>` | A second colleague (Teams chats, meetings) |

Then make some realistic activity. The more you add, the more there is to test.

- **Email:** send a few emails between the users. Include one with a deadline ("please approve the budget by Friday") and one where the CEO promises something ("I'll send the deck tomorrow").
- **Calendar:** from the CEO, create meetings today and tomorrow with the other users. Make at least one a **Teams meeting**.
- **Teams:** have a 1:1 chat and a group chat. Create a team with a channel and post a few messages.
- **Transcripts:** hold a short Teams meeting with **Start transcription** turned on. It needs two people speaking; a second browser profile works.

## 3. Register the app in Microsoft Entra ID

### Option A — portal (no tools needed)
1. Go to **entra.microsoft.com → Identity → Applications → App registrations → New registration**.
   - Name: `AI Chief of Staff (dev)`
   - Supported account types: **Accounts in this organizational directory only**
   - Redirect URI: platform **Web**, value from the table in §5:
     `http://localhost:3000/api/v1/auth/callback` (no-Docker) or
     `http://localhost:8080/api/v1/auth/callback` (Docker).
   - Click **Register**. Copy the **Application (client) ID** and **Directory (tenant) ID**.
2. **Certificates & secrets → Client secrets → New client secret** (expiry 6 months). Copy the
   **Value** straight into `scripts/configure_env.py` when it asks (§4). You can't view it again.
3. **API permissions → Add a permission → Microsoft Graph**, then add the permissions in the two tables below.
4. Click **Grant admin consent for \<tenant\>** and confirm. Every row should show a green check.

**Delegated permissions** (the test profile: everything runs as the signed-in test CEO):

| Permission | Used for |
|---|---|
| `User.Read`, `User.ReadBasic.All`, `People.Read` | Sign-in, people lookup |
| `Mail.ReadWrite`, `Mail.Send` | Read mail, create drafts, send after approval |
| `Calendars.ReadWrite`, `Calendars.Read.Shared` | Calendar, accept or decline, schedule, find free times |
| `Chat.ReadWrite`, `ChatMessage.Send` | Read Teams chats, post after approval |
| `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Read.All` | Channel opt-in and channel messages |
| `OnlineMeetings.Read`, `OnlineMeetingTranscript.Read.All` | Link meetings and read transcripts |

**Application permissions:**

| Permission | Used for |
|---|---|
| `User.Read.All` | The "Application access" check in Settings |

`offline_access`, `openid` and `profile` are added automatically at sign-in.

### Option B — script (Azure CLI)
```bash
curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash
```
```bash
az login --tenant <your-test-tenant>.onmicrosoft.com
```
```bash
./scripts/setup-entra-app.sh http://localhost:3000
```
The script creates the registration, adds every permission above and creates a client secret.
It writes the IDs and secret into `.env` without printing the secret, then asks before granting
admin consent.

## 4. Configure `.env`
```bash
python3 scripts/configure_env.py
```
It asks for the tenant ID, client ID, client secret (hidden input), the test CEO's email, and your Anthropic and Voyage API keys. Voyage is optional; without it, search is keyword-only.

It then:
- generates the token encryption key;
- sets `GRAPH_SYNC_AUTH=delegated` with the scope list above;
- turns off the call-records connector, which needs app permissions;
- keeps a backup of any existing `.env`.

## 5. Run it locally

| | No Docker (this machine) | Docker |
|---|---|---|
| App URL / `PUBLIC_BASE_URL` | `http://localhost:3000` | `http://localhost:8080` |
| Redirect URI to register | `http://localhost:3000/api/v1/auth/callback` | `http://localhost:8080/api/v1/auth/callback` |

### No Docker
One-time installs:
```bash
sudo apt install -y redis-server
```
```bash
make setup
```
Start an embedded PostgreSQL 16 with pgvector (data lives in `~/.local/share/cos-dev`):
```bash
make dev-db
```
Copy the `DATABASE_URL` it prints into `.env`, then apply the migrations:
```bash
make migrate
```
Run API, worker (with the scheduler) and web together; Ctrl+C stops all three:
```bash
make dev
```

### Docker
```bash
make up
```

## 6. First test run
1. Open the app URL (the landing page), click **Sign in**, then **Sign in with Microsoft** as `ceo.test@…`. You land on the dashboard at `/app`. Accept the consent prompt
   if one appears.
2. **Settings → Microsoft Graph connection checks → Run both.** Both should show `ok`.
3. **Settings → Connect Microsoft 365.** The first sync takes a minute or two. Use **Sync now** on any source to repeat it.
4. **Settings → Teams channels:** opt in to your test channel.
5. **Today** shows meetings and inbox. **Ask:** "What's on my calendar today?" or "What did
   cfo.test ask me for?" The answers should include citations.
6. **Brief:** on Today, click **Generate**. **Meetings → a meeting → Generate prep**.
7. **Actions:** in Ask, say "draft a reply to the budget email saying approved". A draft appears in Outlook. Then say "send it". The action waits in **Approvals**; approve it and check Sent Items.
8. Work through [../integration-checklist.md](../integration-checklist.md) and note anything
   that differs.

**Real-time updates:** with plain `localhost`, Microsoft can't reach the webhook, so data refreshes every 20 minutes or when you click **Sync now**. To test webhooks, expose the app over HTTPS with a tunnel:
```bash
devtunnel host -p 3000 --allow-anonymous
```
Set `PUBLIC_BASE_URL` to the tunnel URL, add `<tunnel>/api/v1/auth/callback` as a second
redirect URI, set `SESSION_COOKIE_SECURE=true`, restart, and reconnect in Settings.

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `AADSTS50011` redirect URI mismatch | The redirect URI in Entra must match `PUBLIC_BASE_URL` + `/api/v1/auth/callback` exactly (scheme, host, port). |
| `AADSTS65001` / consent required | Click **Grant admin consent** in API permissions; sign out and back in. |
| `AADSTS7000215` invalid client secret | You copied the secret **ID**, not its **Value**. Create a new secret. |
| Login page shows "not authorised" | The signed-in email must be in `ALLOWED_USER_EMAILS`. |
| "Application access" check fails | `User.Read.All` (Application) needs admin consent. This check doesn't affect delegated mode. |
| Teams sources sync nothing | The test CEO needs a Teams licence and some chats; `ChannelMessage.Read.All` needs admin consent. |
| No transcripts | Transcription must be started in the meeting. Transcripts appear a few minutes after it ends. |
| Chat says "AI service is not configured" | Set `ANTHROPIC_API_KEY` in `.env` and restart. |
| Sync errors in Settings | They show the Graph error code. Check the worker log (`make dev` prints it) and the integration checklist. |

## 8. Later: towards production
For production, switch to `GRAPH_SYNC_AUTH=app` with **Exchange RBAC scoping** to the CEO's mailbox, a Teams application access policy, and certificate credentials.

Also set up Key Vault, then follow [graph-permissions.md](../graph-permissions.md) and [deployment.md](deployment.md).
