"""Sign in from the browser ("Sign in with Microsoft") and pair this computer.

The desktop app opens the server's sign-in page in the system browser. After the person signs
in, the server's /link-desktop page creates a one-time pairing code and sends the browser to
`http://127.0.0.1:<port>/callback?state=...&code=...`, a one-shot listener started here for this
attempt only (the loopback redirect of RFC 8252). The listener:

- binds 127.0.0.1 only, on a port picked by the OS, and closes after one valid callback, on
  cancel, or after 10 minutes (pairing codes expire then);
- accepts the code only with the random `state` made for this attempt, so a page elsewhere
  cannot push someone else's pairing code into this app;
- never logs the request line (it carries the code).

It is separate from the runtime's local API, which needs the per-launch bearer secret that a
browser cannot send.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import html
import secrets
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from cos_runtime.client import PairingError

CALLBACK_PATH = "/callback"
TIMEOUT_SECONDS = 600  # the server's pairing codes last 10 minutes
READ_TIMEOUT_SECONDS = 10
MAX_REQUEST_BYTES = 8192
CODE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")

Pair = Callable[[str, str, str], Awaitable[str]]


def _page(title: str, body: str, ok: bool) -> bytes:
    colour = "#15803d" if ok else "#b91c1c"
    return (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)} · COS AI</title>"
        "<body style='font:15px/1.5 system-ui,sans-serif;background:#f6f7f9;margin:0;"
        "display:flex;min-height:100vh;align-items:center;justify-content:center'>"
        "<main style='background:#fff;border:1px solid #e5e7eb;border-radius:16px;"
        "padding:32px;max-width:420px;text-align:center'>"
        f"<h1 style='font-size:20px;margin:0 0 12px;color:{colour}'>{html.escape(title)}</h1>"
        f"<p style='color:#475569;margin:0'>{html.escape(body)}</p></main></body></html>"
    ).encode()


class BrowserSignIn:
    def __init__(self, pair: Pair) -> None:
        self._pair = pair
        self._server: asyncio.Server | None = None
        self._port = 0
        self._state: str | None = None
        self._server_url = ""
        self._device_name = ""
        self._timeout: asyncio.Task[None] | None = None
        self._status: dict[str, Any] = {"state": "idle"}

    def status(self) -> dict[str, Any]:
        return dict(self._status)

    async def start(self, server_url: str, device_name: str) -> str:
        """Start an attempt (ending any earlier one) and return the URL to open in a browser."""
        await self.cancel(set_idle=False)
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self._port = self._server.sockets[0].getsockname()[1]
        self._state = secrets.token_urlsafe(32)
        self._server_url = server_url.rstrip("/")
        self._device_name = device_name
        self._status = {"state": "waiting"}
        self._timeout = asyncio.create_task(self._expire())
        next_path = f"/link-desktop?port={self._port}&state={self._state}"
        return f"{self._server_url}/api/v1/auth/login?next={quote(next_path, safe='')}"

    async def cancel(self, *, set_idle: bool = True) -> None:
        self._state = None
        if self._timeout is not None and self._timeout is not asyncio.current_task():
            self._timeout.cancel()
        self._timeout = None
        await self._close()
        if set_idle:
            self._status = {"state": "idle"}

    async def _close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 2)

    async def _expire(self) -> None:
        await asyncio.sleep(TIMEOUT_SECONDS)
        if self._state is not None:
            await self.cancel(set_idle=False)
            self._status = {
                "state": "failed",
                "message": "Sign-in timed out. Start again when you're ready.",
            }

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, page = await self._respond(reader)
        except Exception:
            status, page = 400, _page("Something went wrong", "Start again from the app.", False)
        reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found"}
        head = (
            f"HTTP/1.1 {status} {reason.get(status, 'Error')}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(page)}\r\n"
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
            "X-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
        )
        with contextlib.suppress(Exception):
            writer.write(head.encode() + page)
            await writer.drain()
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()

    async def _respond(self, reader: asyncio.StreamReader) -> tuple[int, bytes]:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), READ_TIMEOUT_SECONDS)
        if len(raw) > MAX_REQUEST_BYTES:
            return 400, _page("Request too large", "Start again from the app.", False)
        lines = raw.decode("latin-1").split("\r\n")
        method, target, _ = (lines[0].split(" ", 2) + ["", ""])[:3]
        headers = {
            k.strip().lower(): v.strip()
            for k, _, v in (line.partition(":") for line in lines[1:] if ":" in line)
        }
        if headers.get("host") not in {f"127.0.0.1:{self._port}", f"localhost:{self._port}"}:
            return 403, _page("Not allowed", "Start again from the app.", False)
        url = urlsplit(target)
        if method != "GET" or url.path != CALLBACK_PATH:
            return 404, _page("Not found", "Start again from the app.", False)
        query = parse_qs(url.query)
        state = query.get("state", [""])[0]
        if self._state is None or not hmac.compare_digest(state.encode(), self._state.encode()):
            return 400, _page(
                "This sign-in link has expired",
                "It doesn't match a sign-in started in the COS AI app on this computer. "
                "Start again from the app.",
                False,
            )
        # One callback per attempt, whatever it carries.
        self._state = None
        if self._timeout is not None:
            self._timeout.cancel()
            self._timeout = None
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(self._close()))
        error = query.get("error", [""])[0][:200]
        code = query.get("code", [""])[0].strip().upper()
        if error or not (8 <= len(code) <= 12) or not set(code) <= CODE_CHARS:
            message = error or "The server didn't send a pairing code."
            self._status = {"state": "failed", "message": message}
            return 400, _page("This computer wasn't connected", message, False)
        self._status = {"state": "pairing"}
        try:
            device_id = await self._pair(self._server_url, code, self._device_name)
        except PairingError as exc:
            self._status = {"state": "failed", "message": str(exc)}
            return 400, _page("This computer wasn't connected", str(exc), False)
        except Exception as exc:
            message = f"Couldn't reach the server: {exc}"
            self._status = {"state": "failed", "message": message}
            return 400, _page("This computer wasn't connected", message, False)
        self._status = {"state": "paired", "device_id": device_id}
        return 200, _page(
            "You're signed in",
            "COS AI on this computer is connected. You can close this tab and go back to the app.",
            True,
        )
