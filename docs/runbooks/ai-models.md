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

## What differs from Claude

- Chat only. Meeting notes, briefs, commitments extraction and the Mind still use the organisation's
  Claude account.
- No web search; PDFs and images attached in chat are replaced by a note (text documents are inlined).
- Replies arrive whole, not word by word. `<think>` reasoning is removed.
- Up to 8,192 output tokens per reply; the request timeout is 5 minutes.

## Security

- Keys are envelope-encrypted with the token key (`TOKEN_ENCRYPTION_KEY` / Key Vault), contexts
  `ai-key:<grant id>` and `ai-endpoint-key:<endpoint id>`. The API never returns them (only the last 4
  characters). `rotate-token-keys` does not re-encrypt them (same as webhook and MFA secrets): keep the
  old key in `TOKEN_ENCRYPTION_PREVIOUS_KEYS` after a rotation, or re-enter the keys.
- Only admins add endpoints, so the server only calls addresses an admin chose. People choose among them.
- Deleting an endpoint moves its people back to organisation Claude.

## Rollback

`scripts/deploy.sh rollback`; migration `0021` only adds a table and columns, so the previous release
runs against it unchanged (`alembic downgrade 0020` removes them and every stored AI key).

## Deployed

- **2026-12-18, 03:26 UTC:** release `20261218-032615-52cd7d4` (before: `20261217-154730-ff50606`),
  migration `0020 → 0021` applied. Backup first: `~/cos/shared/predeploy-20261218/cos-20261218T032609Z.dump`
  (checksum checked) with both release manifests and `previous-version.txt`. Checked after: all services
  healthy, no errors in any service, `/healthz`, login, Admin → AI models and Settings load, the new API
  routes require a session. No endpoints configured yet; every person is on organisation Claude.
  Tests: backend 398 passed (1 known fixture-date failure deselected), web lint, type checks and build clean.
