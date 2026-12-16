# Device protocol (v1.1)

This is how a device runtime (the desktop app from Phase 7, later the phone and watch) pairs with,
authenticates to and talks to the Chief of Staff cloud. The server side is implemented in
`backend/app/devices/`, `backend/app/realtime/` and `backend/app/api/v1/{devices,ws}.py`.

## 1. Pairing (once per device)
1. The CEO opens **Devices → Pair a device** on web or desktop. The page shows a code like `GDM6-45QU`: 8 characters, valid 10 minutes, single use.
2. The device generates an **Ed25519 key pair** and stores the private key in the OS keychain (macOS Keychain, Windows Credential Manager, libsecret, Android Keystore). The private key never leaves the device.
3. The device sends:
   ```http
   POST /api/v1/devices/pair
   {"code": "GDM6-45QU", "name": "Priya's MacBook", "platform": "macos|windows|linux|android|ios|wearos",
    "kind": "desktop|mobile|watch", "public_key": "<base64 raw 32 bytes>", "app_version": "0.1.0",
    "capabilities": {"tools": [ToolSpec, ...]}}
   → 201 {"device_id": "<uuid>"}
   ```
   The endpoint is rate-limited to 10 attempts per minute per IP.

   Desktop "Sign in with Microsoft" uses the same code: the web page `/link-desktop` creates it for
   the account signed in through Microsoft and hands it to the desktop app's one-shot loopback
   listener (`http://127.0.0.1:<port>/callback`, guarded by a random `state`). See
   `apps/desktop/README.md` (Sign-in).

## 2. Authentication (every connection)
```http
POST /api/v1/devices/{device_id}/challenge            → {"nonce": "..."}            (valid 2 min, single use)
POST /api/v1/devices/{device_id}/token
     {"nonce": "...", "signature": base64(Ed25519.sign("cos-device-auth:{device_id}:{nonce}"))}
                                                       → {"access_token": "...", "expires_in": 900}
```
The token is only used to open the WebSocket. Revoking the device deletes every token and closes the socket.

## 3. WebSocket: `wss://<host>/api/v1/devices/ws`
Send the header `Authorization: Bearer <access_token>`. Each message is one JSON object.

**Device → cloud**

| `type` | Fields | Meaning |
|---|---|---|
| `hello` | `app_version`, `capabilities` | Send after connecting; updates the registry |
| `ping` | | Refreshes presence (the device is online for 90 s after each ping) |
| `tool_result` | `call_id`, `ok`, `output` \| `error` | Answer to a `tool_call` |
| `stop_all` | | The local kill switch was pressed: every task pauses and every device gets `stop` |

**Cloud → device**

| `type` | Fields | Meaning |
|---|---|---|
| `tool_call` | `call_id`, `tool`, `input`, `task_id` | Run a tool and reply with `tool_result` within 120 s |
| `stop` | | Release mouse and keyboard immediately and abandon running tool calls |
| `revoke` | | This device was revoked: delete local credentials and stop |
| `ping` | | Heartbeat (about every 30 s) |

**Close codes:** `4401` means the token is invalid or expired (re-authenticate); `4403` means the device was revoked.

## 4. Capabilities, ToolSpec and autonomy (v1.1)
`capabilities` (in `pair` and `hello`; send a new `hello` whenever the CEO changes settings):
```json
{"tools": [ToolSpec, ...],
 "autonomy": {"fs_move": "auto", "clipboard_read": "off", ...},
 "unhinged": false,
 "computer": {"available": true, "width": 1280, "height": 800}}
```
ToolSpec:
```json
{"name": "fs_delete", "description": "Delete files", "risk_level": "read" | "draft" | "act",
 "floor": true, "input_schema": {"type": "object", "properties": {...}}}
```
The cloud agent sees device tools as `device_<name>` and decides each call like this:

| Condition | Cloud behaviour |
|---|---|
| `floor: true` | Approval **every time**, even when `unhinged` |
| autonomy `off` | Tool is not offered to the agent |
| `read` tool, or autonomy `auto`, or `unhinged` | Runs immediately |
| autonomy `ask_once` | The first use in a task needs approval; later uses in that task reuse it |
| autonomy `ask` | Approval every time |

Defaults: `read` and `draft` are auto; `act` is ask_once; floor actions are always ask.

**Approved calls** carry `"_approval_id": "<uuid>"` in `tool_call.input`. The runtime must strip it before executing and must **independently** enforce:
- granted folders;
- autonomy (refuse an ask or ask_once call that has no approval id, remembering ask_once grants per `(task_id, tool)`);
- the floor (refuse any floor call without an approval id).

A compromised cloud alone therefore cannot trigger a floor action.

**Computer use.** The cloud declares Claude's `computer_toolset_20260801` and forwards each member call as the device tool `computer`, with input `{"member": "<name>", ...member params}`. The members are:
- `screenshot`, `zoom{region}`
- `left_click` / `right_click` / `middle_click` / `double_click` / `triple_click{coordinate?, text?}`
- `left_click_drag{start_coordinate, coordinate, text?}`, `mouse_move{coordinate}`
- `left_mouse_down`, `left_mouse_up`, `cursor_position`
- `scroll{scroll_direction, scroll_amount, coordinate?, text?}`
- `type{text}`, `key{text, repeat?}`, `hold_key{text, duration}`, `wait{duration}`

Output for each member:
- `screenshot` and `zoom`: `{"image": {"media_type": "image/png", "data": "<base64>"}}`
- `cursor_position`: `{"text": "X=…, Y=…"}`
- everything else: `{"text": "OK"}`

Screenshots and coordinates:
- Screenshots must fit within the long-edge limit (the runtime uses ≤ 1280 px).
- Coordinates are in screenshot pixels; the runtime scales them to real screen coordinates.
- `capabilities.computer.width`/`height` report the screenshot size.

On `stop`, release all held keys and mouse buttons immediately.

## 5. Security notes
- The runtime must check every `tool_call` against its **local** permissions too (granted folders, autonomy level, floor). The cloud is not the only gate.
- Never put the access token in a URL.
- Pin TLS to the system trust store; refuse plain `ws://` outside `localhost` development.
