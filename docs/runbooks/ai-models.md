# AI models: Claude or a locally hosted model, per person

Added 2026-12-18 (migration `0021`). Code: `backend/app/agent/providers.py` (who uses what),
`backend/app/agent/openai_compat.py` (OpenAI-compatible adapter), `backend/app/api/v1/ai_settings.py`
(API); UI: Admin → AI models, Admin → People (per person), Settings → AI model.

## Choices, per person (stored on the access entry, so it can be set before first sign-in)

| Choice | Uses | Key |
| --- | --- | --- |
| Organisation Claude (default) | `ANTHROPIC_API_KEY` on the server | server's |
| Claude with own key | Claude, the person's own Anthropic key | required |
| An endpoint | an organisation endpoint (Admin → AI models) | person's key if set, else the endpoint's shared key, else none |

Admins set it on the People page; people can change it in Settings (needs a recent sign-in).
Every change is audited (`admin.ai_endpoint_*`, `admin.ai_model_set`, `ai_model_set`).

## Endpoints

Any OpenAI-compatible server: vLLM, Ollama (`http://host:11434/v1`), LM Studio
(`http://host:1234/v1`), llama.cpp server, or a hosted gateway. Give the base URL up to `/v1`
(a pasted `/chat/completions` is trimmed), the model name exactly as the server knows it, and a key if
the server needs one. Use **Test** before saving. The API server must be able to reach the endpoint
(it runs in Docker on 172.16.5.123: use an address reachable from there, not `localhost`).

"Model can use tools": leave on for models with function calling (Qwen 2.5/3, Llama 3.1+, Mistral
Small/Large, ...). Off: chat answers only from what it is given and can't look up mail, calendar,
documents or memory.

## People ask, admins approve (since 2026-12-18)

A person's change in Settings → AI model is a **request**; their current model keeps working until an admin
approves it in Admin → People (badge "Pending AI request", dialog: Test request / Approve / Reject).

- Own Claude key: must start with `sk-ant-` and must work (checked with Anthropic's free model list before the
  request is saved; 422 with the reason otherwise).
- Own endpoint (`custom`): any OpenAI-compatible address, model and key are accepted, without a check.
- An organisation endpoint, or back to organisation Claude.
- `PUT /me/ai` (202) records it, `DELETE /me/ai/request` withdraws it; `POST /admin/users/{id}/ai/approve |
  reject | test-request`. Audit: `ai_model_requested`, `ai_model_request_cancelled`,
  `admin.ai_request_approved`, `admin.ai_request_rejected`. Admins can still set a model directly.
- **Admins' own change applies at once** (200, `applied: true`, audit `ai_model_changed`). A stored key only follows
  the same provider and address, so a Claude key is never sent to a local server.
- **No "confirm it's you" step for AI settings** (since 2026-12-18, the owner's decision): Settings → AI model,
  per-person AI, approvals and organisation endpoints. It is still asked when adding or removing people and API tokens.
- **Creating a person** (Admin → People → Give someone access) can set their AI model from the start: their own Claude
  key (checked with Anthropic first; nothing is created if it fails), an organisation endpoint, or their own endpoint.

## What differs from Claude

- Chat only. Meeting notes, briefs, commitments extraction and the Mind still use the organisation's
  Claude account.
- No web search; PDFs and images attached in chat are replaced by a note (text documents are inlined).
- Replies arrive whole, not word by word. `<think>` reasoning is removed, and every request asks for no hidden
  reasoning (`reasoning_effort: "none"`; Qwen 3.5 2B on CPU: "Hello" 2.5 s instead of minutes). A server that refuses
  the option (HTTP 400/422) is asked again without it, remembered until the API restarts.
- Ollama's default context is 4,096 tokens, smaller than the assistant's instructions: set `OLLAMA_CONTEXT_LENGTH`
  (e.g. 16384) on the model server, or the start of the conversation is cut off.
- Up to 8,192 output tokens per reply; the request timeout is 5 minutes.

## Security

- Keys are envelope-encrypted with the token key (`TOKEN_ENCRYPTION_KEY` / Key Vault), contexts
  `ai-key:<grant id>` and `ai-endpoint-key:<endpoint id>`. The API never returns them (only the last 4
  characters). `rotate-token-keys` does not re-encrypt them (same as webhook and MFA secrets): keep the
  old key in `TOKEN_ENCRYPTION_PREVIOUS_KEYS` after a rotation, or re-enter the keys.
- The server only calls addresses an admin chose or approved: organisation endpoints are added by admins,
  and a person's own endpoint (provider `custom`) is used only after an admin approves the request.
- A request's key is sealed with context `ai-request-key:<grant id>` and re-sealed as `ai-key:<grant id>`
  on approval; rejecting or withdrawing deletes it.
- Deleting an endpoint moves its people back to organisation Claude.

## Rollback

`scripts/deploy.sh rollback`; migrations `0021` and `0022` only add a table and columns (`alembic downgrade 0021`
removes the request columns and pending requests), and migration `0021` only adds a table and columns, so the previous release
runs against it unchanged (`alembic downgrade 0020` removes them and every stored AI key).

## Deployed

- **2026-12-18, 03:26 UTC:** release `20261218-032615-52cd7d4` (before: `20261217-154730-ff50606`),
  migration `0020 → 0021` applied. Backup first: `~/cos/shared/predeploy-20261218/cos-20261218T032609Z.dump`
  (checksum checked) with both release manifests and `previous-version.txt`. Checked after: all services
  healthy, no errors in any service, `/healthz`, login, Admin → AI models and Settings load, the new API
  routes require a session. No endpoints configured yet; every person is on organisation Claude.
  Tests: backend 398 passed (1 known fixture-date failure deselected), web lint, type checks and build clean.
- **2026-12-18, 04:57 UTC:** release `20261218-045659-541947e` (before: `20261218-032615-52cd7d4`), migration
  `0021 → 0022` (`access_grants.ai_custom`, `ai_request`, `ai_request_key`). Backup first:
  `~/cos/shared/predeploy-20261218b/cos-20261218T045643Z.dump` (checksum checked) with both release manifests
  and `previous-version.txt`. Includes: AI requests with admin approval, own endpoint, password section removed
  from Settings, desktop update banner. Checked after: all 10 services healthy, no API errors, `/healthz`, `/app`,
  Settings and Admin load, new routes require a session. Tests: backend 398 passed (1 known fixture-date failure
  deselected); web lint, type checks and build clean; desktop shell 9 passed.
- **2026-12-18, desktop 0.5.6** (commit `29a7897`): one-click updates (shell checks every 6 h and notifies once per
  version; "Update now" in the workspace banner or the tray installs and restarts) and a `linux-x86_64-deb` entry in the
  updater manifest. Linux built locally; macOS (aarch64, x64) and Windows on GitHub Actions run 50227222529, signed
  here. The first upload broke at ~220 MB when the laptop changed networks and left both manifests at 0.5.6 with most
  files missing; both manifests were restored from `predeploy-20261218b` (0.5.5) within minutes, then the upload was
  redone. Checked after: all 12 files on the server match local sha256, every updater URL returns 200, download page
  and updater both offer 0.5.6. 0.5.5 has no one-click update, so 0.5.5 users install 0.5.6 once by hand.

## Two sign-ins: workspace and admin console (since 2026-12-18)

- **Microsoft sign-in** (and sign-in links, and the desktop app) opens the **workspace** for everyone, admins
  included. These sessions are never admin sessions: `/api/v1/admin/*` answers 403 `admin_sign_in_required` and
  `/auth/me` reports `role: "member"`.
- **Admin sign-in**: on the sign-in page, "Administrator sign-in" = password + authenticator code (two-step is
  mandatory for admins; the first sign-in after `reset-mfa` asks to set it up). It opens the **admin console** only.
- Admin password: `scripts/deploy.sh set-password <email>` (typed hidden); lost authenticator:
  `scripts/deploy.sh reset-mfa`.
- **Deployed 2026-12-18, 08:39 UTC:** release `20261218-083930-1adb140` (before: `20261218-075743-0185087`), no migration.
  Backup first: `~/cos/shared/predeploy-20261218d/cos-20261218T083923Z.dump` (checksum checked) with manifests,
  `previous-version.txt` and `env.prod.bak`. Checked after: all services up, no errors, `/login` shows
  "Sign in with Microsoft — Opens your workspace" and "Administrator sign-in", `/api/v1/admin/*` 401 without a session.
  Rollback: `scripts/deploy.sh rollback`.

## Monthly AI allowance and work-only chat (since 2026-12-18)

> Since 2026-12-21 both are also set in the admin console (Settings), and each person can have their own
> limit, top-ups and requests for more: see `docs/runbooks/admin-console.md`.

- **Allowance:** each person may spend `AI_MONTHLY_CAP_USD` (default **$10**) a calendar month (UTC) on the
  organisation's Claude key: chat replies, reports and the background assistant, estimated from
  `app/agent/pricing.py` (`app/agent/allowance.py`). At the cap chat answers with a short notice instead of
  calling the model, reports are the plain (no-AI) version and the background assistant skips its model
  calls, until the 1st. Their own Claude key or a model endpoint isn't counted or capped. Admin → Usage
  shows "Allowance used" per person; Settings → AI model shows each person theirs. `0` = no cap.
  Not counted (organisation-wide, not per person): meeting summaries and item extraction.
- **Work only:** `CHAT_WORK_ONLY=true` (default) adds an instruction to the chat prompts: clearly personal or
  leisure requests get a warm one-or-two-sentence pointer to the Claude app (claude.ai, desktop, mobile);
  anything plausibly for work is answered; people in distress are always helped first.
- **New organisation key:** `scripts/deploy.sh set-anthropic-key` asks for the key (typed hidden), checks it
  with Anthropic, backs up `.env.prod` (`.env.prod.bak-<time>`, mode 600), saves it and restarts the services.
- **Deployed 2026-12-18, 10:00 UTC** (run by the admin from their terminal): release `20261218-100029-75a00b2`
  (before: `20261218-092840-ca0aa20`), no migration. Backups: the sidecar's pre-deploy dump plus
  `~/cos/shared/predeploy-20261218f/cos-20261218T100046Z.dump` (checksum checked) with `env.prod.bak`. Checked
  after: all services up, no errors, `AI_MONTHLY_CAP_USD=10`, `CHAT_WORK_ONLY=true`, `set-anthropic-key`
  available. Highest spend this month at deploy: $0.20. Rollback: `scripts/deploy.sh rollback`.

### Incident 2026-12-18 10:06–10:12 UTC: new Anthropic key (two short outages, AI calls failing)

- **10:05:51** the admin ran `set-anthropic-key`; the key was valid and saved (backup `.env.prod.bak-20261218T100551Z`).
- **Outage 1, 10:06:04–10:07:32 (≈90 s, 105 failed requests from two people and health checks):** the command
  recreated the API container but not nginx, which kept the old container's address (502). Fixed by restarting nginx.
- **AI calls failing (10:06–10:10):** `ANTHROPIC_WORKSPACE_ID` still held the old account's workspace; with the new
  key Anthropic answered 404 "workspace not found" (the key check had not sent that header). With the admin's
  approval it was cleared (backup `.env.prod.bak-20261218T100838Z-workspace`); a key belongs to one workspace.
- **Outage 2, ≈10:09–10:12:** recreating nginx by hand without `COS_CERTS_DIR`/`COS_RELEASES_DIR` (set by
  `remote.sh`) left it without its certificate (restart loop). Fixed by recreating nginx and backup with them.
- **Verified after:** all services up with the right mounts; `/healthz`, `/login`, `/app`, `/releases/latest.json`
  200; a real request with the new key answered; no AI errors in the worker.
- **Fix in the command** (from the next deploy): it recreates nginx and backup after the restart, and checks the key
  together with the saved workspace ID, asking before clearing it. Until that deploy, don't run `set-anthropic-key`.
- Lesson: restart containers on the server only through `remote.sh` (`compose()` passes the shared folders).
- **Fix deployed 2026-12-18, 10:13 UTC:** release `20261218-101331-8d6ac0b` (before: `20261218-100029-75a00b2`),
  no migration. Backup: `~/cos/shared/predeploy-20261218g/cos-20261218T101309Z.dump` (checksum checked). Checked
  after: all services up, no errors, nginx mounts correct, `set-anthropic-key` now recreates nginx and checks the
  workspace ID, `ANTHROPIC_WORKSPACE_ID` still empty, a real AI request answered. Michael's upload started at
  10:00:12 was cut off by the 10:00 deploy (20 MB received, status `recording`); the retention sweep closes it
  after 24 h; he needs to upload that file again.

## Meeting notes and AI spend (2026-12-18)

- Meeting digests (`DIGEST_VERSION = digest-2026-12-18`) now hold a detailed summary (1-4
  paragraphs) and `notes` by topic with timestamps and specific points, besides decisions, action
  items, questions and chapters. The prompt puts accuracy first: only what the transcript says,
  misheard words marked "(unclear)", no guessed owners or dates. Effort: `DIGEST_EFFORT` (default
  `high`), `max_tokens` 20,000.
- Each digest keeps its `model` and `usage`, so its cost appears in the person's AI spend. Meeting
  notes are not counted toward the monthly allowance (they keep working at the cap).
- `/agent/usage` now adds meeting notes and the background assistant to `today`/`month` and returns
  `month_parts` (chat, reports, meetings, background). The right-hand panel shows "AI spend": this
  month, today, the breakdown, tokens and the allowance bar (refreshed every minute while open).
