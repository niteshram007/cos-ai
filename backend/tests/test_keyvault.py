import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from app.core.crypto import DecryptionError, EnvelopeCipher, LocalKeyProvider
from app.core.keyvault import AzureKeyVaultKeyProvider, build_key_provider

VAULT = "https://cos-test.vault.azure.net"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class FakeVault:
    """Reversible stand-in for RSA-OAEP: wrapped = version-tag || reversed(payload)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_next = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer kv-token"
        assert request.url.params["api-version"] == "7.4"
        _, _, name, version, op = request.url.path.split("/")
        body = json.loads(request.content)
        assert name == "cos-kek" and body["alg"] == "RSA-OAEP-256"
        self.calls.append((version, op))
        if self.fail_next:
            self.fail_next -= 1
            return httpx.Response(503, headers={"Retry-After": "0"})
        value = _unb64url(body["value"])
        tag = version.encode()[:8].ljust(8, b"_")
        if op == "wrapkey":
            return httpx.Response(200, json={"kid": "x", "value": _b64url(tag + value[::-1])})
        if value[:8] != tag:
            return httpx.Response(400, json={"error": {"code": "BadParameter"}})
        return httpx.Response(200, json={"kid": "x", "value": _b64url(value[8:][::-1])})


@pytest.fixture
def vault():
    fake = FakeVault()
    client = httpx.Client(transport=httpx.MockTransport(fake))
    return fake, client


def _provider(client, version="ver2", **kw):
    return AzureKeyVaultKeyProvider(
        VAULT, "cos-kek", version, token_provider=lambda: "kv-token", http=client, **kw
    )


def test_envelope_round_trip_and_cache(vault):
    fake, client = vault
    cipher = EnvelopeCipher(_provider(client))
    blob = cipher.encrypt(b"refresh-token", context="token_cache:p1")
    assert blob.key_version == "ver2"
    assert cipher.decrypt(blob, context="token_cache:p1") == b"refresh-token"
    assert cipher.decrypt(blob, context="token_cache:p1") == b"refresh-token"
    assert [op for _, op in fake.calls] == ["wrapkey", "unwrapkey"]  # second unwrap cached


def test_context_binding_enforced(vault):
    _, client = vault
    cipher = EnvelopeCipher(_provider(client))
    blob = cipher.encrypt(b"x", context="token_cache:alice")
    with pytest.raises(DecryptionError):
        cipher.decrypt(blob, context="token_cache:bob")


def test_old_key_version_unwraps_after_rotation(vault):
    fake, client = vault
    blob = EnvelopeCipher(_provider(client, version="ver1")).encrypt(b"x", context="c")
    rotated = EnvelopeCipher(_provider(client, version="ver2"))
    assert rotated.decrypt(blob, context="c") == b"x"
    assert fake.calls[-1] == ("ver1", "unwrapkey")


def test_retries_transient_errors(vault, monkeypatch):
    fake, client = vault
    monkeypatch.setattr("app.core.keyvault.time.sleep", lambda s: None)
    fake.fail_next = 2
    blob = EnvelopeCipher(_provider(client)).encrypt(b"x", context="c")
    assert blob.wrapped_key


def test_hard_failure_raises(vault):
    _, client = vault
    cipher = EnvelopeCipher(_provider(client))
    blob = cipher.encrypt(b"x", context="c")
    tampered = blob.__class__(blob.ciphertext, b"garbage" + blob.wrapped_key, blob.key_version)
    with pytest.raises(DecryptionError):
        cipher.decrypt(tampered, context="c")


def test_cache_expiry(vault):
    fake, client = vault
    cipher = EnvelopeCipher(_provider(client, cache_ttl_seconds=0))
    blob = cipher.encrypt(b"x", context="c")
    cipher.decrypt(blob, context="c")
    cipher.decrypt(blob, context="c")
    assert [op for _, op in fake.calls].count("unwrapkey") == 2


def test_build_key_provider_selection():
    local = build_key_provider(
        SimpleNamespace(
            key_vault_url=None,
            token_encryption_key=base64.b64encode(b"k" * 32).decode(),
            token_encryption_key_version="v1",
        )
    )
    assert isinstance(local, LocalKeyProvider) and local.key_version == "v1"
    kv = build_key_provider(
        SimpleNamespace(
            key_vault_url=VAULT,
            key_vault_key_name="cos-kek",
            key_vault_key_version="abc123",
            token_encryption_key="",
            token_encryption_key_version="v1",
        )
    )
    assert isinstance(kv, AzureKeyVaultKeyProvider) and kv.key_version == "abc123"
    with pytest.raises(RuntimeError):
        build_key_provider(SimpleNamespace(key_vault_url=VAULT, key_vault_key_name="k"))
