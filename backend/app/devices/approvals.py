"""Signed device-tool approvals.

When the cloud sends a device a call the CEO approved (or a grant from earlier in the task), it
attaches `_approval`: base64url(json payload) "." base64url(Ed25519 signature over the first
part). The desktop runtime pins this server's public key at pairing and refuses any call that
needs approval on the device without a valid token, so a model (or anything else that can put
text into a tool call) cannot forge one.

Payload: {"v":1, "aid": approval id, "dev": device id, "tool": tool name,
          "in": sha256 hex of the canonical JSON of the tool input (keys starting "_" removed),
          "exp": unix seconds, "n": random nonce}

Key: APPROVAL_SIGNING_KEY (base64 32-byte seed), else HKDF-SHA256 over TOKEN_ENCRYPTION_KEY
(info "cos-device-approval-v1"). With Key Vault only, APPROVAL_SIGNING_KEY is required.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import secrets
import time
import uuid
from functools import lru_cache
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.core.config import get_settings

APPROVAL_TTL_SECONDS = 300
HKDF_INFO = b"cos-device-approval-v1"


class ApprovalKeyUnavailable(Exception):
    """No APPROVAL_SIGNING_KEY and no TOKEN_ENCRYPTION_KEY to derive it from."""


def strip_private(data: dict[str, Any]) -> dict[str, Any]:
    """Drop keys starting with "_" (reserved for the transport, never tool input)."""
    return {k: v for k, v in data.items() if not (isinstance(k, str) and k.startswith("_"))}


def input_hash(data: dict[str, Any]) -> str:
    blob = json.dumps(
        strip_private(data), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode_key_material(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return value.encode("utf-8")


@lru_cache(maxsize=4)
def _key_for(seed_b64: str, kek: str) -> Ed25519PrivateKey:
    if seed_b64:
        try:
            seed = base64.b64decode(seed_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ApprovalKeyUnavailable("APPROVAL_SIGNING_KEY is not valid base64") from exc
        if len(seed) != 32:
            raise ApprovalKeyUnavailable("APPROVAL_SIGNING_KEY must be 32 bytes (base64)")
        return Ed25519PrivateKey.from_private_bytes(seed)
    if kek:
        seed = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=HKDF_INFO).derive(
            _decode_key_material(kek)
        )
        return Ed25519PrivateKey.from_private_bytes(seed)
    raise ApprovalKeyUnavailable(
        "set APPROVAL_SIGNING_KEY (base64 32-byte seed) to sign device approvals"
    )


def signing_key() -> Ed25519PrivateKey:
    settings = get_settings()
    return _key_for(settings.approval_signing_key, settings.token_encryption_key)


def public_key_b64() -> str:
    raw = signing_key().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def public_key_or_none() -> str | None:
    try:
        return public_key_b64()
    except ApprovalKeyUnavailable:
        return None


def sign_approval(
    *,
    approval_id: uuid.UUID | str,
    device_id: uuid.UUID | str,
    tool: str,
    tool_input: dict[str, Any],
    ttl: int = APPROVAL_TTL_SECONDS,
    now: float | None = None,
    nonce: str | None = None,
    key: Ed25519PrivateKey | None = None,
) -> str:
    payload = {
        "v": 1,
        "aid": str(approval_id),
        "dev": str(device_id),
        "tool": tool,
        "in": input_hash(tool_input),
        "iat": int(time.time() if now is None else now),
        "exp": int((time.time() if now is None else now) + ttl),
        "n": nonce or secrets.token_urlsafe(16),
    }
    body = _b64u(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = (key or signing_key()).sign(body.encode("ascii"))
    return f"{body}.{_b64u(signature)}"
