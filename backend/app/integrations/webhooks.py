"""Outbound webhooks: COS AI posts an event to a URL the user configured.

Security: off unless OUTBOUND_WEBHOOKS_ENABLED (meeting notes leave the server); https only;
hosts that resolve to private, loopback, link-local or reserved addresses are refused (SSRF),
unless WEBHOOK_ALLOW_PRIVATE_HOSTS; no redirects are followed; every request is signed:
  X-COS-Timestamp: <unix seconds>
  X-COS-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>.<body>" with the webhook secret>
Payloads carry notes (summary, decisions, actions), never transcripts or audio.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import get_settings

EVENTS = ("meeting.notes_ready", "weekly.digest_ready")
FORMATS = ("json", "slack")
TIMEOUT = 10.0


class WebhookError(Exception):
    pass


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(24)


def _cipher():  # noqa: ANN202
    from app.auth.token_store import get_cipher

    return get_cipher()


def seal_secret(secret: str, webhook_id: uuid.UUID, kind: str = "webhook") -> bytes:
    from app.core.crypto import pack_blob

    return pack_blob(_cipher().encrypt(secret.encode(), context=f"{kind}:{webhook_id}"))


def open_secret(blob: bytes, webhook_id: uuid.UUID, kind: str = "webhook") -> str:
    from app.core.crypto import unpack_blob

    return _cipher().decrypt(unpack_blob(blob), context=f"{kind}:{webhook_id}").decode()


def seal_url(url: str, webhook_id: uuid.UUID) -> bytes:
    return seal_secret(url, webhook_id, kind="webhook-url")


def open_url(blob: bytes, webhook_id: uuid.UUID) -> str:
    return open_secret(blob, webhook_id, kind="webhook-url")


def resolve(url: str) -> tuple[str, str]:
    """(url, address to connect to). Raise WebhookError unless the URL is https and every
    address its host resolves to is public. The caller connects to that exact address (pinned),
    so a DNS answer that changes between this check and the request can't redirect it."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname:
        raise WebhookError("the URL must start with https://")
    if parts.username or parts.password:
        raise WebhookError("the URL must not contain a user name or password")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise WebhookError(f"cannot resolve {parts.hostname}") from exc
    if not infos:
        raise WebhookError(f"cannot resolve {parts.hostname}")
    if not get_settings().webhook_allow_private_hosts:
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global or ip.is_multicast:
                raise WebhookError(f"{parts.hostname} resolves to a private or reserved address")
    return url.strip(), str(infos[0][4][0])


def check_url(url: str) -> str:
    return resolve(url)[0]


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "")[:255]


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def slack_text(event: str, data: dict[str, Any]) -> str:
    if event == "weekly.digest_ready":
        return f"*{data.get('title', 'Weekly meetings digest')}*\n{data.get('markdown', '')[:3000]}"
    lines = [f"*Meeting notes: {data.get('subject') or 'meeting'}*", data.get("summary") or ""]
    if data.get("decisions"):
        lines.append("*Decisions*")
        lines += [f"• {d}" for d in data["decisions"][:10]]
    if data.get("action_items"):
        lines.append("*Action items*")
        lines += [f"• {a}" for a in data["action_items"][:15]]
    if data.get("link"):
        lines.append(data["link"])
    return "\n".join(line for line in lines if line)


def body_for(fmt: str, event: str, data: dict[str, Any]) -> bytes:
    if fmt == "slack":
        return json.dumps({"text": slack_text(event, data)}).encode()
    return json.dumps({"event": event, "id": str(uuid.uuid4()), "data": data}).encode()


def deliver(url: str, fmt: str, secret: str, event: str, data: dict[str, Any]) -> int:
    """POST once; returns the HTTP status. Raises WebhookError (with a generic message) on a
    refused URL or any network error. Connects to the address checked in resolve(), with the
    TLS certificate still verified against the real host name; reads only the status line and
    headers, never the response body; follows no redirects."""
    url, address = resolve(url)  # again at send time: DNS may have changed since it was saved
    parts = urlsplit(url)
    ip = ipaddress.ip_address(address)
    netloc = f"[{address}]" if ip.version == 6 else address
    if parts.port:
        netloc += f":{parts.port}"
    pinned = parts._replace(netloc=netloc).geturl()
    host_header = parts.hostname + (f":{parts.port}" if parts.port else "")
    body = body_for(fmt, event, data)
    ts = int(time.time())
    headers = {
        "Host": host_header,
        "Content-Type": "application/json",
        "User-Agent": "COS-AI-Webhooks/1",
        "X-COS-Event": event,
        "X-COS-Timestamp": str(ts),
        "X-COS-Signature": sign(secret, ts, body),
    }
    timeout = httpx.Timeout(TIMEOUT, connect=5.0)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            request = client.build_request(
                "POST",
                pinned,
                content=body,
                headers=headers,
                extensions={"sni_hostname": parts.hostname},
            )
            response = client.send(request, stream=True)
            try:
                return response.status_code
            finally:
                response.close()
    except httpx.HTTPError as exc:
        raise WebhookError("could not deliver (connection failed or timed out)") from exc


def meeting_payload(event: Any, digest: dict[str, Any]) -> dict[str, Any]:
    base = get_settings().public_base_url.rstrip("/")
    return {
        "meeting_id": str(event.id),
        "subject": event.subject,
        "start": event.occurred_at.isoformat(),
        "summary": digest.get("summary"),
        "decisions": [d.get("description") for d in digest.get("decisions", [])],
        "action_items": [
            f"{a.get('owner_name') or 'Someone'}: {a.get('description')}"
            + (f" (due {a['due_date']})" if a.get("due_date") else "")
            for a in digest.get("action_items", [])
        ],
        "link": f"{base}/app/meetings/{event.id}",
    }
