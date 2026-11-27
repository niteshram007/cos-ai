"""Azure Key Vault-backed key-encryption key (KEK) for envelope encryption.

The KEK never leaves Key Vault: data keys are wrapped/unwrapped with the vault's `wrapkey` /
`unwrapkey` operations (RSA-OAEP-256). Unwrapped data keys are cached briefly in memory so a
burst of token-cache reads does not hit the vault for every request.

Authentication uses the Azure managed identity endpoint (IMDS) by default; pass `token_provider`
to use another credential (e.g. a workload identity token, or a stub in tests).
"""

from __future__ import annotations

import base64
import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

import httpx

from app.core.crypto import DecryptionError, KeyProvider, LocalKeyProvider

API_VERSION = "7.4"
ALGORITHM = "RSA-OAEP-256"
VAULT_RESOURCE = "https://vault.azure.net"
IMDS_TOKEN_URL = "http://169.254.169.254/metadata/identity/oauth2/token"  # noqa: S105

TokenProvider = Callable[[], str]


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class ManagedIdentityToken:
    """Access token for Key Vault from the Azure Instance Metadata Service, cached until shortly
    before expiry."""

    def __init__(self, client_id: str | None = None, http: httpx.Client | None = None) -> None:
        self._client_id = client_id
        self._http = http or httpx.Client(timeout=5.0)
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires_at - 300:
                return self._token
            params = {"api-version": "2018-02-01", "resource": VAULT_RESOURCE}
            if self._client_id:
                params["client_id"] = self._client_id
            r = self._http.get(IMDS_TOKEN_URL, params=params, headers={"Metadata": "true"})
            r.raise_for_status()
            data = r.json()
            self._token = str(data["access_token"])
            self._expires_at = float(data.get("expires_on", time.time() + 3600))
            return self._token


class AzureKeyVaultKeyProvider:
    """`KeyProvider` whose KEK is an RSA key in Azure Key Vault.

    `key_version` is the Key Vault key version used for new wraps. Blobs wrapped under an older
    version still unwrap, because the version is stored with each blob and sent back to the vault.

    The associated data (`aad`) used by `EnvelopeCipher` is bound by prefixing a SHA-256 digest of
    it to the data key before wrapping and checking it on unwrap: RSA-OAEP has no AAD of its own.
    """

    def __init__(
        self,
        vault_url: str,
        key_name: str,
        key_version: str,
        *,
        token_provider: TokenProvider | None = None,
        http: httpx.Client | None = None,
        cache_ttl_seconds: float = 300.0,
        cache_size: int = 256,
    ) -> None:
        if not key_version:
            raise ValueError("Key Vault key version is required (pin the version you wrap with)")
        self._vault = vault_url.rstrip("/")
        self._key_name = key_name
        self.key_version = key_version
        self._token = token_provider or ManagedIdentityToken()
        self._http = http or httpx.Client(timeout=10.0)
        self._ttl = cache_ttl_seconds
        self._cache_size = cache_size
        self._cache: OrderedDict[bytes, tuple[float, bytes]] = OrderedDict()
        self._lock = threading.Lock()

    def _post(self, version: str, op: str, value: bytes) -> bytes:
        url = f"{self._vault}/keys/{self._key_name}/{version}/{op}"
        last: Exception | None = None
        for attempt in range(3):
            try:
                r = self._http.post(
                    url,
                    params={"api-version": API_VERSION},
                    headers={"Authorization": f"Bearer {self._token()}"},
                    json={"alg": ALGORITHM, "value": _b64url_encode(value)},
                )
            except httpx.TransportError as exc:
                last = exc
            else:
                if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(float(r.headers.get("Retry-After", 2**attempt)))
                    continue
                if r.is_error:
                    raise DecryptionError(f"Key Vault {op} failed: HTTP {r.status_code}")
                return _b64url_decode(r.json()["value"])
            time.sleep(2**attempt)
        raise DecryptionError(f"Key Vault {op} failed: {last}")

    def wrap(self, dek: bytes, aad: bytes) -> bytes:
        return self._post(self.key_version, "wrapkey", hashlib.sha256(aad).digest() + dek)

    def unwrap(self, wrapped: bytes, aad: bytes, key_version: str) -> bytes:
        cache_key = hashlib.sha256(key_version.encode() + b"\x00" + wrapped).digest()
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(cache_key)
            if hit and hit[0] > now:
                self._cache.move_to_end(cache_key)
                payload = hit[1]
            else:
                payload = b""
        if not payload:
            payload = self._post(key_version, "unwrapkey", wrapped)
            with self._lock:
                self._cache[cache_key] = (now + self._ttl, payload)
                while len(self._cache) > self._cache_size:
                    self._cache.popitem(last=False)
        digest, dek = payload[:32], payload[32:]
        if digest != hashlib.sha256(aad).digest() or len(dek) != 32:
            raise DecryptionError("wrapped key does not belong to this context")
        return dek

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()


def build_key_provider(settings: Any) -> KeyProvider:
    """Key Vault when KEY_VAULT_URL is configured, otherwise the local KEK from settings."""
    vault_url = getattr(settings, "key_vault_url", None)
    if vault_url:
        key_name = getattr(settings, "key_vault_key_name", None)
        key_version = getattr(settings, "key_vault_key_version", None)
        if not key_name or not key_version:
            raise RuntimeError("KEY_VAULT_KEY_NAME and KEY_VAULT_KEY_VERSION are required")
        return AzureKeyVaultKeyProvider(
            vault_url,
            key_name,
            key_version,
            token_provider=ManagedIdentityToken(
                getattr(settings, "key_vault_identity_client_id", None)
            ),
        )
    if not settings.token_encryption_key:
        raise RuntimeError("Set KEY_VAULT_URL or TOKEN_ENCRYPTION_KEY")
    return LocalKeyProvider.from_b64(
        settings.token_encryption_key, settings.token_encryption_key_version
    )
