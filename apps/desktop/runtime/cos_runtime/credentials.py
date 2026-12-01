"""Device credentials in the OS keychain: the device's Ed25519 private key, the server's pinned
approval-signing public key, and the key that encrypts local data (activity log, thumbnails).

Order: OS keyring (macOS Keychain, Windows Credential Manager, Secret Service/KWallet). If the
OS has no keyring backend, fall back to files in the data dir (0600) and log a warning —
weaker, because the key that decrypts them sits on the same disk.
COS_CREDENTIAL_BACKEND=file forces the file store (tests, headless CI).
"""

from __future__ import annotations

import base64
import logging
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from cos_runtime.securefs import write_private

log = logging.getLogger(__name__)
SERVICE = "ChiefOfStaff"
KEY_NAME = "device_private_key"
APPROVAL_KEY_NAME = "server_approval_public_key"
DATA_KEY_NAME = "local_data_key"


def _keyring_usable() -> bool:
    if os.environ.get("COS_CREDENTIAL_BACKEND") == "file":
        return False
    try:
        import keyring
        from keyring.backends import fail

        backend = keyring.get_keyring()
        return not isinstance(backend, fail.Keyring) and getattr(backend, "priority", 0) > 0
    except Exception:
        return False


class CredentialStore:
    def __init__(self, data_dir: Path) -> None:
        self._dir = data_dir
        self.use_keyring = _keyring_usable()
        if not self.use_keyring:
            log.warning("no OS keyring available; using an encrypted file in the data dir")

    # --- file fallback ---------------------------------------------------------------
    def _fernet(self) -> Fernet:
        key_file = self._dir / ".credkey"
        if not key_file.exists():
            write_private(key_file, Fernet.generate_key())
        return Fernet(key_file.read_bytes())

    def _file(self, name: str = KEY_NAME) -> Path:
        return self._dir / ("credentials.enc" if name == KEY_NAME else f"{name}.enc")

    def _get(self, name: str) -> str | None:
        if self.use_keyring:
            import keyring

            return keyring.get_password(SERVICE, name)
        path = self._file(name)
        if not path.exists():
            return None
        try:
            return self._fernet().decrypt(path.read_bytes()).decode()
        except InvalidToken:
            log.error("credential file %s could not be decrypted", path.name)
            return None

    def _set(self, name: str, value: str) -> None:
        if self.use_keyring:
            import keyring

            keyring.set_password(SERVICE, name, value)
            return
        write_private(self._file(name), self._fernet().encrypt(value.encode()))

    def _delete(self, name: str) -> None:
        if self.use_keyring:
            import keyring
            from keyring.errors import PasswordDeleteError

            try:
                keyring.delete_password(SERVICE, name)
            except PasswordDeleteError:
                pass
        self._file(name).unlink(missing_ok=True)

    # --- API ---------------------------------------------------------------------------
    def save_private_key(self, key: Ed25519PrivateKey) -> None:
        raw = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        self._set(KEY_NAME, base64.b64encode(raw).decode())

    def load_private_key(self) -> Ed25519PrivateKey | None:
        value = self._get(KEY_NAME)
        if not value:
            return None
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(value))

    # The server's approval-signing public key (base64 raw 32 bytes), pinned on first use.
    def save_approval_key(self, key_b64: str) -> None:
        self._set(APPROVAL_KEY_NAME, key_b64)

    def load_approval_key(self) -> str | None:
        return self._get(APPROVAL_KEY_NAME) or None

    def wipe_approval_key(self) -> None:
        self._delete(APPROVAL_KEY_NAME)

    def data_key(self) -> bytes:
        """The AES-256 key for local data at rest. Created on first use; survives unpairing.
        Without a keyring it lives in a 0600 file next to the data (logged at startup)."""
        if self.use_keyring:
            try:
                value = self._get(DATA_KEY_NAME)
                if not value:
                    value = base64.b64encode(secrets.token_bytes(32)).decode()
                    self._set(DATA_KEY_NAME, value)
                return base64.b64decode(value)
            except Exception as exc:  # keyring locked or broken: fall back to the file
                log.warning("keyring unavailable for the local data key (%s); using a file", exc)
        path = self._dir / ".datakey"
        if not path.exists():
            log.warning("local data key stored in a 0600 file (no OS keyring)")
            write_private(path, base64.b64encode(secrets.token_bytes(32)))
        return base64.b64decode(path.read_bytes())

    def wipe(self) -> None:
        """Forget the pairing: the device key and the pinned server key (not the data key)."""
        self._delete(KEY_NAME)
        self._delete(APPROVAL_KEY_NAME)


def public_key_b64(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
