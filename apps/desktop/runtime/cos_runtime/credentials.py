"""Device credentials (Ed25519 private key) in the OS keychain.

Order: OS keyring (macOS Keychain, Windows Credential Manager, Secret Service/KWallet). If the
OS has no keyring backend, fall back to an encrypted file in the data dir and log a warning —
weaker, because the key that decrypts it sits on the same disk.
COS_CREDENTIAL_BACKEND=file forces the file store (tests, headless CI).
"""

from __future__ import annotations

import base64
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

log = logging.getLogger(__name__)
SERVICE = "ChiefOfStaff"
KEY_NAME = "device_private_key"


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
            key_file.write_bytes(Fernet.generate_key())
            os.chmod(key_file, 0o600)
        return Fernet(key_file.read_bytes())

    def _file(self) -> Path:
        return self._dir / "credentials.enc"

    # --- API ---------------------------------------------------------------------------
    def save_private_key(self, key: Ed25519PrivateKey) -> None:
        raw = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        value = base64.b64encode(raw).decode()
        if self.use_keyring:
            import keyring

            keyring.set_password(SERVICE, KEY_NAME, value)
            return
        self._file().write_bytes(self._fernet().encrypt(value.encode()))
        os.chmod(self._file(), 0o600)

    def load_private_key(self) -> Ed25519PrivateKey | None:
        value: str | None
        if self.use_keyring:
            import keyring

            value = keyring.get_password(SERVICE, KEY_NAME)
        else:
            if not self._file().exists():
                return None
            try:
                value = self._fernet().decrypt(self._file().read_bytes()).decode()
            except InvalidToken:
                log.error("credential file could not be decrypted")
                return None
        if not value:
            return None
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(value))

    def wipe(self) -> None:
        if self.use_keyring:
            import keyring
            from keyring.errors import PasswordDeleteError

            try:
                keyring.delete_password(SERVICE, KEY_NAME)
            except PasswordDeleteError:
                pass
        self._file().unlink(missing_ok=True)


def public_key_b64(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
