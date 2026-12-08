"""Device client: pairing, Ed25519 challenge auth and the device WebSocket (protocol v1)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import re
import ssl
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urljoin, urlsplit

import httpx
import websockets
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.exceptions import ConnectionClosed, InvalidStatus

from cos_runtime import __version__
from cos_runtime.config import platform_name
from cos_runtime.credentials import public_key_b64
from cos_runtime.tools.base import ToolError

if TYPE_CHECKING:
    from cos_runtime.runtime import Runtime

log = logging.getLogger(__name__)
PING_SECONDS = 25
MAX_BACKOFF = 60.0
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class PairingError(Exception):
    """Pairing or sign-in was refused. `reason` is a stable code the UI can branch on."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


class Revoked(Exception):
    pass


class ServerError(Exception):
    """A device-authenticated server call failed (not a revocation)."""


# Password sign-in errors from POST /api/v1/devices/pair-password → (reason, message).
PASSWORD_ERRORS: dict[int, tuple[str, str]] = {
    401: ("wrong_password", "Wrong email or password."),
    403: ("suspended", "This account is suspended. Contact your administrator."),
    404: (
        "password_disabled",
        "Password sign-in is turned off on this server. Use a pairing code instead.",
    ),
    429: ("rate_limited", "Too many sign-in attempts. Try again in 15 minutes."),
}
# 401 details from pair-password that mean something other than a wrong password.
PASSWORD_401_DETAILS: dict[str, tuple[str, str]] = {
    "mfa_required": ("mfa_required", "Enter the 6-digit code from your authenticator app"),
    "wrong code": ("wrong_code", "That code is not right. Check your authenticator app."),
}
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
_DOCUMENT_ID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _detail(r: httpx.Response) -> str:
    try:
        body = r.json()
        detail = body.get("detail") if isinstance(body, dict) else None
    except ValueError:
        detail = None
    return str(detail) if detail else r.text[:200]


def check_server_url(url: str) -> str:
    parts = urlsplit(url.strip().rstrip("/"))
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise PairingError("server URL must start with https://")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise PairingError("plain http is only allowed for localhost development")
    return f"{parts.scheme}://{parts.netloc}"


def ws_url(server_url: str) -> str:
    base = check_server_url(server_url)
    return (
        ("wss://" if base.startswith("https://") else "ws://")
        + base.split("://", 1)[1]
        + "/api/v1/devices/ws"
    )


NOTIFY_PREFIX = "COS_NOTIFY "


def announce(msg: dict[str, Any]) -> None:
    """Hand an alert to the desktop shell (one stdout line; the shell shows a system
    notification). Only plain text fields cross the boundary."""
    data = {
        k: str(msg.get(k) or "")[:300]
        for k in ("title", "body", "link", "kind")
        if isinstance(msg.get(k), str)
    }
    if data.get("title"):
        print(NOTIFY_PREFIX + json.dumps(data, ensure_ascii=False), flush=True)


def system_ssl_context() -> ssl.SSLContext:
    """TLS verification against the operating system's trust store (Keychain, Windows
    certificate store, /etc/ssl), so a company or private CA trusted on the computer works.
    Python's bundled certificate list would ignore it."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:  # pragma: no cover - truststore is a declared dependency
        return ssl.create_default_context()


def _disposition_filename(header: str) -> str:
    """File name from Content-Disposition. Prefers RFC 5987 `filename*=utf-8''Q3%20plan.docx`
    (percent-decoded), then `filename="notes.txt"`. The caller still sanitises it."""
    m = re.search(r"filename\*\s*=\s*([A-Za-z0-9_-]+)'[^']*'([^;]+)", header)
    if m:
        charset = m.group(1).lower()
        try:
            return unquote(m.group(2).strip().strip('"'), encoding=charset, errors="replace")
        except LookupError:
            return unquote(m.group(2).strip().strip('"'), errors="replace")
    m = re.search(r'filename\s*=\s*"([^"]*)"', header) or re.search(
        r"filename\s*=\s*([^;]+)", header
    )
    return m.group(1).strip() if m else ""


class DeviceClient:
    def __init__(
        self,
        runtime: Runtime,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        connect: Callable[..., Any] | None = None,
    ) -> None:
        self.runtime = runtime
        self.transport = transport
        self._connect = connect or websockets.connect
        self.connected = False
        self._ws: Any = None
        self._task: asyncio.Task[None] | None = None
        self._calls: set[asyncio.Task[None]] = set()
        self._ssl = system_ssl_context()
        self._access_token: str | None = None

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=20.0, verify=self._ssl)

    # --- pairing / auth ------------------------------------------------------------------
    async def pair(self, server_url: str, code: str, device_name: str) -> str:
        """Pair with a one-time code from the web dashboard."""
        return await self._pair(
            server_url, "/api/v1/devices/pair", {"code": code.strip()}, device_name
        )

    async def pair_password(
        self,
        server_url: str,
        email: str,
        password: str,
        device_name: str,
        *,
        code: str | None = None,
    ) -> str:
        """Sign in with the account's email and password (plus the authenticator code when the
        account has two-step verification); this also pairs the computer. The password and code
        are only sent to the server, never logged or stored."""
        auth = {"email": email.strip(), "password": password}
        if code and code.strip():
            auth["code"] = code.strip()[:32]
        return await self._pair(
            server_url,
            "/api/v1/devices/pair-password",
            auth,
            device_name,
            errors=PASSWORD_ERRORS,
            details=PASSWORD_401_DETAILS,
        )

    async def _pair(
        self,
        server_url: str,
        path: str,
        auth: dict[str, str],
        device_name: str,
        *,
        errors: dict[int, tuple[str, str]] | None = None,
        details: dict[str, tuple[str, str]] | None = None,
    ) -> str:
        base = check_server_url(server_url)
        key = Ed25519PrivateKey.generate()
        name = device_name.strip()[:128] or "Desktop"
        body = {
            **auth,
            "name": name,
            "platform": platform_name(),
            "kind": "desktop",
            "public_key": public_key_b64(key),
            "app_version": __version__,
            "capabilities": self.runtime.capabilities(),
        }
        async with self._http() as http:
            r = await http.post(f"{base}{path}", json=body)
        if r.status_code != 201:
            if details and r.status_code == 401 and _detail(r) in details:
                reason, message = details[_detail(r)]
                raise PairingError(message, reason=reason, status=r.status_code)
            if errors and r.status_code in errors:
                reason, message = errors[r.status_code]
                raise PairingError(message, reason=reason, status=r.status_code)
            raise PairingError(
                f"pairing failed ({r.status_code}): {_detail(r)}", status=r.status_code
            )
        answer = r.json()
        device_id = str(answer["device_id"])
        self.runtime.credentials.save_private_key(key)
        self.runtime.approvals.forget()
        self.runtime.credentials.wipe_approval_key()
        approval_key = answer.get("approval_key")
        if isinstance(approval_key, str) and approval_key:
            self.runtime.approvals.pin(approval_key)
        self._access_token = None
        s = self.runtime.store.settings
        s.server_url, s.device_id, s.device_name = base, device_id, name
        self.runtime.store.save()
        self.start()
        return device_id

    async def ensure_approval_key(self) -> None:
        """Fetch the server's approval-signing key with the device token and pin it on first
        use. A different key from an already pinned one is refused (and logged loudly)."""
        r, _ = await self._device_request("GET", "/api/v1/devices/approval-key")
        if r.status_code != 200:
            log.warning("could not fetch the approval key (HTTP %s)", r.status_code)
            return
        try:
            key = str(r.json()["approval_key"])
        except (ValueError, KeyError, TypeError):
            log.warning("the server sent an invalid approval key response")
            return
        self.runtime.approvals.pin(key)

    async def token(self) -> str:
        s = self.runtime.store.settings
        key = self.runtime.credentials.load_private_key()
        if not s.device_id or key is None:
            raise Revoked("not paired")
        async with self._http() as http:
            r = await http.post(f"{s.server_url}/api/v1/devices/{s.device_id}/challenge")
            if r.status_code == 404:
                raise Revoked("device unknown or revoked")
            r.raise_for_status()
            nonce = r.json()["nonce"]
            signature = key.sign(f"cos-device-auth:{s.device_id}:{nonce}".encode())
            r = await http.post(
                f"{s.server_url}/api/v1/devices/{s.device_id}/token",
                json={"nonce": nonce, "signature": base64.b64encode(signature).decode()},
            )
            if r.status_code == 404:
                raise Revoked("device unknown or revoked")
            r.raise_for_status()
            self._access_token = str(r.json()["access_token"])
            return self._access_token

    def forget_token(self) -> None:
        self._access_token = None

    async def _device_request(
        self,
        method: str,
        path: str,
        read: Callable[[httpx.Response], Awaitable[Any]] | None = None,
        *,
        json: Any = None,
        content: bytes | None = None,
    ) -> tuple[httpx.Response, Any]:
        """A request authenticated with the device access token. A cached token is reused; on
        401 the device re-authenticates (challenge → token) and retries once. Raises Revoked on
        403 (device revoked) or when the device is unknown. `read` consumes a 200 response body
        as a stream; otherwise the body is read in full."""
        s = self.runtime.store.settings
        if not self.runtime.paired:
            raise Revoked("not paired")
        fresh = self._access_token is None
        token = self._access_token or await self.token()
        async with self._http() as http:
            while True:
                headers = {"Authorization": f"Bearer {token}"}
                async with http.stream(
                    method, f"{s.server_url}{path}", headers=headers, json=json, content=content
                ) as r:
                    if r.status_code == 401 and not fresh:
                        fresh = True
                        token = await self.token()
                        continue
                    if r.status_code == 403:
                        self._access_token = None
                        raise Revoked("device revoked")
                    if read is not None and r.status_code == 200:
                        return r, await read(r)
                    await r.aread()
                    return r, None

    async def workspace_link(self) -> str:
        """A one-time URL that signs the workspace window in with a session bound to this device.
        Always returned on the server origin the user signed in to."""
        s = self.runtime.store.settings
        r, _ = await self._device_request("POST", f"/api/v1/devices/{s.device_id}/session-handoff")
        if r.status_code == 404:
            raise ServerError(
                "The server does not support the desktop workspace yet (update the server)."
            )
        if r.status_code != 200:
            raise ServerError(f"The server refused the workspace link ({r.status_code}).")
        try:
            raw = str(r.json()["url"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ServerError("The server sent an invalid workspace link.") from exc
        base = check_server_url(s.server_url)
        parts = urlsplit(urljoin(base + "/", raw))
        if parts.scheme not in ("https", "http") or not parts.path.startswith("/"):
            raise ServerError("The server sent an invalid workspace link.")
        # Pin the link to the origin we paired with (the server may know itself by another name).
        return base + parts.path + (f"?{parts.query}" if parts.query else "")

    async def fetch_document(self, document_id: str) -> tuple[str, str, bytes]:
        """Download one of the owner's documents: (filename, content type, bytes)."""
        if not isinstance(document_id, str) or not _DOCUMENT_ID.match(document_id):
            raise ToolError("'document_id' must be a document id (UUID)")

        async def read(r: httpx.Response) -> bytes:
            declared = r.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_DOCUMENT_BYTES:
                raise ToolError("document is larger than 50 MB")
            data = bytearray()
            async for chunk in r.aiter_bytes():
                data += chunk
                if len(data) > MAX_DOCUMENT_BYTES:
                    raise ToolError("document is larger than 50 MB")
            return bytes(data)

        try:
            r, body = await self._device_request(
                "GET", f"/api/v1/devices/documents/{document_id}", read
            )
        except Revoked as exc:
            raise ToolError("this computer is not paired (or was removed)") from exc
        except httpx.HTTPError as exc:
            raise ToolError(f"could not reach the server: {exc}") from exc
        if r.status_code == 404:
            raise ToolError("document not found")
        if r.status_code != 200:
            raise ToolError(f"document download failed (HTTP {r.status_code})")
        name = _disposition_filename(r.headers.get("content-disposition", ""))
        content_type = r.headers.get("content-type", "application/octet-stream").split(";")[0]
        return name, content_type.strip(), body

    # --- connection loop ------------------------------------------------------------------
    def start(self) -> None:
        if self.runtime.paired and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self.run_forever())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: S110
                pass
            self._task = None
        for t in list(self._calls):
            t.cancel()
        self.connected = False

    async def run_forever(self) -> None:
        backoff = 1.0
        while self.runtime.paired:
            try:
                token = await self.token()
                url = ws_url(self.runtime.store.settings.server_url)
                async with self._connect(
                    url,
                    additional_headers={"Authorization": f"Bearer {token}"},
                    **({"ssl": self._ssl} if url.startswith("wss://") else {}),
                    open_timeout=15,
                    ping_interval=None,
                    max_size=8 * 1024 * 1024,
                ) as ws:
                    self._ws, self.connected, backoff = ws, True, 1.0
                    try:
                        await self.ensure_approval_key()
                    except Revoked:
                        raise
                    except Exception as exc:
                        log.warning("approval key check failed: %s", exc)
                    await self.send_hello()
                    await self._session(ws)
            except Revoked:
                await self.runtime.on_revoked()
                return
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else None
                if code == 4403:
                    await self.runtime.on_revoked()
                    return
                log.info("device socket closed", extra={"code": code})
            except InvalidStatus as exc:
                log.info("device socket refused", extra={"status": exc.response.status_code})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("device connection failed: %s", exc)
            finally:
                self._ws, self.connected = None, False
            await asyncio.sleep(backoff * (0.5 + random.random()))  # noqa: S311 - jitter
            backoff = min(backoff * 2, MAX_BACKOFF)

    async def _session(self, ws: Any) -> None:
        async def pinger() -> None:
            while True:
                await asyncio.sleep(PING_SECONDS)
                await ws.send(json.dumps({"type": "ping"}))

        ping_task = asyncio.create_task(pinger())
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type") if isinstance(msg, dict) else None
                if kind == "tool_call":
                    task = asyncio.create_task(self._handle_call(msg))
                    self._calls.add(task)
                    task.add_done_callback(self._calls.discard)
                elif kind == "notify":
                    announce(msg)
                elif kind == "stop":
                    self.runtime.halt()
                elif kind == "revoke":
                    raise Revoked("revoked by the dashboard")
        finally:
            ping_task.cancel()

    async def _handle_call(self, msg: dict[str, Any]) -> None:
        call_id = msg.get("call_id")
        raw_input = msg.get("input")
        tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
        try:
            output = await self.runtime.execute(
                str(msg.get("tool")), tool_input, msg.get("task_id")
            )
            payload = {"type": "tool_result", "call_id": call_id, "ok": True, "output": output}
        except ToolError as exc:
            payload = {"type": "tool_result", "call_id": call_id, "ok": False, "error": str(exc)}
        await self.send(payload)

    async def send(self, message: dict[str, Any]) -> bool:
        ws = self._ws
        if ws is None:
            return False
        try:
            await ws.send(json.dumps(message, default=str))
            return True
        except ConnectionClosed:
            return False

    async def send_hello(self) -> None:
        await self.send(
            {
                "type": "hello",
                "app_version": __version__,
                "capabilities": self.runtime.capabilities(),
            }
        )
