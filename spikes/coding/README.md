# Spike: coding agent (coding-agent plan, phase 0)

Answers the plan's go/no-go questions before any product code is written:

1. Can the desktop runtime carry the Claude Agent SDK (size, start time), on Linux, macOS and Windows?
2. Can the SDK's engine talk only to our gateway (no Anthropic key on the desktop), with prompt
   caching, streaming, token refresh and per-call metering intact?
3. Does it fix real bugs in this repo, under our own permission callback, at an acceptable cost?
4. Can the production server carry the gateway without hurting the live app?

Nothing here ships. The production gateway will live in `backend/app/api/v1/` (device tokens,
per-person budgets, audit log); the agent in `apps/desktop/runtime/`.

| File | What it is |
|---|---|
| `gateway.py` | Streaming pass-through to Anthropic: bearer token, model allowlist, spend cap, usage log, `SPIKE_FAKE=1` canned answers |
| `server.sh` | `up` / `tunnel` / `usage` / `down` for the gateway on the server (capped container, 127.0.0.1 only) |
| `sidecar_probe.py` | The runtime entry point plus `probe-sdk` / `probe-tools` modes, to freeze with PyInstaller |
| `build_probe.py` | Builds that on the current OS and measures size, start time and both probes |
| `evals.py` | Seeds a real bug into a copy of the runtime, asks the agent to fix it from a bug report, grades with the original test suite |
| `loadtest.py` | N concurrent streams through the gateway while timing the live app's `/healthz` |

## Run it

```bash
spikes/coding/server.sh up          # gateway on the server, $20 cap
spikes/coding/server.sh tunnel      # in its own terminal; leave running
export ANTHROPIC_BASE_URL=http://127.0.0.1:18089 ANTHROPIC_AUTH_TOKEN="$(cat ~/.cos-spike-token)"
```

**macOS and Windows** (on the machine that builds the desktop releases; needs Python 3.10+ and
SSH access to the server, so the tunnel works from there):

```bash
python3 -m venv .venv-spike
.venv-spike/bin/pip install -e "apps/desktop/runtime[build]" claude-agent-sdk
.venv-spike/bin/python spikes/coding/build_probe.py
```

On Windows use `py -3.12 -m venv .venv-spike`, `.venv-spike\Scripts\pip` and
`.venv-spike\Scripts\python`, and set the two variables with
`$env:ANTHROPIC_BASE_URL="http://127.0.0.1:18089"` and
`$env:ANTHROPIC_AUTH_TOKEN="<token>"` (the token comes from `~/.cos-spike-token` on the machine
that ran `server.sh up`). Windows also needs Git for Windows installed: the engine's shell tool
uses Git Bash. Send back everything `build_probe.py` prints.

Evals and load test (Linux, after `up` and `tunnel`):

```bash
.venv-spike/bin/python spikes/coding/evals.py check --python "$PWD/.venv-spike/bin/python"
.venv-spike/bin/python spikes/coding/evals.py run   --python "$PWD/.venv-spike/bin/python" --out eval-results.jsonl
```

Clean-up, removes every spike container and file on the server and the local token:
`spikes/coding/server.sh down`.

## Results

**2026-12-15, Linux (dev laptop, Kali x86_64) and the production server (2 vCPU, 7 GB).**
SDK `claude-agent-sdk` 0.2.194, engine 2.1.347. Total model spend for the whole spike: **$2.27**
(112 calls, cap was $20). Every spike container and file was removed from the server afterwards
(`server.sh down`); the live app stayed healthy throughout.

| Question | Result |
|---|---|
| Size | Today's sidecar 112 MB. SDK Python code adds 6.5 MB (runtime 119 MB). The engine is one 313 MB executable (119 MB compressed). Engine *inside* the onefile sidecar: 275 MB file. |
| Start time | Engine as a separate file: runtime ready in 2.0 s (unchanged). Engine inside: 3.7 s, because the onefile unpacks 313 MB on every launch. **Ship the engine as its own file**, downloaded when the coding agent is first turned on, so desktop installs and updates stay small. |
| Frozen build works | Yes: `probe-sdk` and `probe-tools` (a real shell call and a file read through our permission callback) pass from the frozen binary. |
| Gateway only, no key on the desktop | Yes: `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN`. The engine sends 9 `anthropic-beta` flags; passing headers through unchanged is required. |
| Prompt caching | Works through the gateway: 91.3% of eval input tokens were cache reads. |
| Token refresh | `apiKeyHelper` works: after a 401 the engine re-ran the helper and retried by itself; with `CLAUDE_CODE_API_KEY_HELPER_TTL_MS` it fetched a fresh token before the next turn. Device tokens can be short-lived. |
| Metering | Gateway metering matched the SDK's own cost figure to the cent ($2.2657 vs $2.26 for the evals). |
| Evals (Opus 5.5) | **11/11 seeded security bugs fixed**, graded by the original suite (plus a hidden check where the suite misses the bug). $2.26 total, $0.18 median per task, 58 s median (max 111 s), 11 turns median (max 30). The agent added a regression test in 10 of 11. [raw results](results/2026-12-15-evals-linux.jsonl) |
| Load (server) | Gateway capped at 0.5 CPU / 256 MB, canned 2 s streams. Direct: 100 concurrent streams all completed, first byte 35 ms → 104 ms (10 → 100 streams), 44 MB. Through the real relay path: first byte 46 ms → 241 ms, 21% CPU, 46 MB, all 160 calls metered. Live app `/healthz` p50 3 ms, max 28 ms, no failures. |
| Engine memory | About 138 MB resident per running session on the desktop. |
| macOS | not run yet: `build_probe.py` on the Mac release machine (also prints the engine's code signature, needed for notarisation). |
| Windows | not run yet: `build_probe.py` on the Windows release machine (needs Git for Windows for the shell tool). |

**Findings that change the plan**

1. The server's Anthropic key is organisation-wide: every gateway call must send
   `anthropic-workspace-id` (the backend already does). The production gateway must too.
2. The gateway must ask Anthropic for an uncompressed stream (`accept-encoding: identity`);
   with gzip it cannot read the usage events to meter and cap spend.
3. In the default permission mode the engine runs Read, Grep and Glob inside its working folder
   **without** calling `can_use_tool`. Our permission check and audit log must sit in a
   `PreToolUse` hook (sees every call), with `can_use_tool` only for the approval prompt.
4. The runtime's own tests missed 5 of the first 12 seeded bugs. Four are harmless because a
   second layer covers them (`check()` enforces the floor itself; `_approval` is removed before
   hashing; the read-only shell runs `shlex`-split argv with no shell, so `$HOME` never expands).
   One is a real test gap: nothing tests that `doas` is refused like `sudo`. A 13th candidate,
   the Windows `.git\` backslash path, can't fail on Linux and is untested there. Worth a small
   test follow-up.
5. Evals were small single-file bugs in a familiar repo with a fast test suite. They show the
   pipe works and costs are sane; they do not yet show multi-file feature work. Phase 1 should
   add 5 larger tasks (multi-file change, failing build, ambiguous report).
