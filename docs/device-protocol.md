# Device protocol (v1)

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

## 4. ToolSpec
```json
{"name": "list_files", "description": "List files in a granted folder",
 "risk_level": "read" | "draft" | "act",
 "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}
```
- The agent sees device tools as `device_<name>`.
- **Phase 6 bridges `read` tools only.** `draft` and `act` tools arrive with the local permission model (autonomy levels and the always-ask floor) in Phases 7–8.
- Tool output is treated as untrusted content and redacted before it reaches the model.

## 5. Security notes
- The runtime must check every `tool_call` against its **local** permissions too (granted folders, autonomy level, floor). The cloud is not the only gate.
- Never put the access token in a URL.
- Pin TLS to the system trust store; refuse plain `ws://` outside `localhost` development.
