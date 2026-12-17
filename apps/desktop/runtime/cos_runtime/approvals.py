"""Signed approvals from the server.

A tool call that needs the CEO's approval on this device (its level is ask, floor, or ask_once
not yet unlocked) must carry `_approval`: base64url(json payload) "." base64url(Ed25519 sig),
signed by the server's approval key. The device pins that public key on first use (returned at
pairing, or fetched once with the device token) and never replaces it.

Payload: {"v":1, "aid": approval id, "dev": device id, "tool": tool name,
          "in": sha256 of the canonical JSON of the input (keys starting "_" removed),
          "exp": unix seconds, "n": random nonce}
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from cos_runtime.credentials import CredentialStore
from cos_runtime.tools.base import Refused

log = logging.getLogger(__name__)
MAX_TOKEN_LEN = 4096
MAX_LIFETIME_SECONDS = 600  # refuse tokens that claim to be valid for longer than this
CLOCK_SKEW_SECONDS = 60


def strip_private(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if not (isinstance(k, str) and k.startswith("_"))}


def input_hash(data: dict[str, Any]) -> str:
    blob = json.dumps(
        strip_private(data), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def decode_public_key(key_b64: str) -> Ed25519PublicKey:
    raw = base64.b64decode(key_b64, validate=True)
    if len(raw) != 32:
        raise ValueError("approval key must be 32 bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


@dataclass(frozen=True)
class Grant:
    approval_id: str
    tool: str
    expires_at: float


class ApprovalVerifier:
    def __init__(self, credentials: CredentialStore) -> None:
        self._credentials = credentials
        self._lock = threading.Lock()
        self._cached: tuple[str, Ed25519PublicKey] | None = None
        self._used_aids: dict[str, float] = {}
        # Used tokens are remembered in memory only; refusing tokens issued before this process
        # started means a restart can't be used to replay one.
        self._started = time.time()
        self._used_nonces: dict[str, float] = {}

    # --- pinned key ----------------------------------------------------------------------
    def pinned_key(self) -> str | None:
        return self._credentials.load_approval_key()

    def _public_key(self) -> Ed25519PublicKey | None:
        stored = self.pinned_key()
        if not stored:
            return None
        if self._cached is None or self._cached[0] != stored:
            try:
                self._cached = (stored, decode_public_key(stored))
            except (ValueError, binascii.Error):
                log.error("the pinned approval key is invalid")
                return None
        return self._cached[1]

    def pin(self, key_b64: str) -> bool:
        """Trust on first use. Returns False (and logs loudly) if a different key is offered
        while one is pinned; the pinned key is never replaced (unpair to reset)."""
        try:
            decode_public_key(key_b64)
        except (ValueError, binascii.Error):
            log.error("the server offered an invalid approval key; ignored")
            return False
        with self._lock:
            current = self.pinned_key()
            if current is None:
                self._credentials.save_approval_key(key_b64)
                log.info("pinned the server's approval key")
                return True
            if current == key_b64:
                return True
        log.critical(
            "SECURITY: the server presented a DIFFERENT approval-signing key than the one pinned "
            "at pairing. Keeping the pinned key; approvals signed with the new key will be "
            "refused. Sign out and sign in again only if your administrator rotated the key."
        )
        return False

    def forget(self) -> None:
        with self._lock:
            self._cached = None
            self._used_aids.clear()
            self._used_nonces.clear()

    # --- verification --------------------------------------------------------------------
    def _prune(self, now: float) -> None:
        for store in (self._used_aids, self._used_nonces):
            for key in [k for k, exp in store.items() if exp < now - CLOCK_SKEW_SECONDS]:
                del store[key]

    def verify(
        self,
        token: Any,
        *,
        device_id: str,
        tool: str,
        data: dict[str, Any],
        single_use: bool,
        now: float | None = None,
    ) -> Grant:
        """Check a signed approval for this exact call. Raises Refused when it is not valid."""
        now = time.time() if now is None else now
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LEN:
            raise Refused("the approval is malformed")
        key = self._public_key()
        if key is None:
            raise Refused("this device has no pinned approval key yet; reconnect to the server")
        try:
            body_b64, sig_b64 = token.split(".")
            body, signature = _b64d(body_b64), _b64d(sig_b64)
        except (ValueError, binascii.Error) as exc:
            raise Refused("the approval is malformed") from exc
        try:
            key.verify(signature, body_b64.encode("ascii"))
        except (InvalidSignature, UnicodeEncodeError) as exc:
            raise Refused("the approval signature is not valid") from exc
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise Refused("the approval is malformed") from exc
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise Refused("unsupported approval version")
        aid, nonce, exp = payload.get("aid"), payload.get("n"), payload.get("exp")
        if not isinstance(aid, str) or not aid or not isinstance(nonce, str) or not nonce:
            raise Refused("the approval is malformed")
        if not device_id or payload.get("dev") != device_id:
            raise Refused("the approval is for another device")
        if payload.get("tool") != tool:
            raise Refused("the approval is for another tool")
        if payload.get("in") != input_hash(data):
            raise Refused("the approval does not match this input")
        if not isinstance(exp, (int, float)) or exp < now:
            raise Refused("the approval has expired")
        if exp > now + MAX_LIFETIME_SECONDS:
            raise Refused("the approval lifetime is too long")
        iat = payload.get("iat")
        if not isinstance(iat, (int, float)) or iat > exp:
            raise Refused("the approval is malformed")
        if iat < self._started - CLOCK_SKEW_SECONDS:
            raise Refused("the approval was issued before this app started; approve it again")
        with self._lock:
            self._prune(now)
            if nonce in self._used_nonces or (single_use and aid in self._used_aids):
                raise Refused("the approval was already used")
            self._used_nonces[nonce] = float(exp)
            if single_use:
                self._used_aids[aid] = float(exp)
        return Grant(approval_id=aid, tool=tool, expires_at=float(exp))
