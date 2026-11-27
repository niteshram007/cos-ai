"""Operational commands: `python -m app.cli <command>`.

generate-kek          Print a new base64 32-byte key-encryption key.
rotate-token-keys     Re-encrypt every stored OAuth token cache with the current key version.
                      Old local keys: TOKEN_ENCRYPTION_PREVIOUS_KEYS="v1:<b64>,v0:<b64>".
                      With Key Vault, older key versions are unwrapped by the vault itself.
verify-audit-chain    Check the audit log hash chain; exit code 1 if it is broken.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys
from typing import Any

from sqlalchemy import select

from app.audit.writer import verify_chain
from app.core.config import get_settings
from app.core.crypto import (
    EncryptedBlob,
    EnvelopeCipher,
    KeyProvider,
    LocalKeyProvider,
    generate_kek_b64,
)
from app.core.keyvault import build_key_provider
from app.db.models import AuditLog, OAuthTokenCache
from app.db.session import get_sessionmaker


def _previous_local_keys() -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    raw = os.environ.get("TOKEN_ENCRYPTION_PREVIOUS_KEYS", "")
    for entry in filter(None, (e.strip() for e in raw.split(","))):
        version, sep, b64 = entry.partition(":")
        if not sep or not version or not b64:
            raise SystemExit(f"Malformed TOKEN_ENCRYPTION_PREVIOUS_KEYS entry: {entry[:12]}…")
        keys[version] = base64.b64decode(b64, validate=True)
    return keys


def rotation_provider(settings: Any) -> KeyProvider:
    if getattr(settings, "key_vault_url", None):
        return build_key_provider(settings)
    current = settings.token_encryption_key_version
    keys = _previous_local_keys()
    keys[current] = base64.b64decode(settings.token_encryption_key, validate=True)
    return LocalKeyProvider(keys, current)


async def rotate_token_keys(*, force: bool = False) -> dict[str, int]:
    provider = rotation_provider(get_settings())
    cipher = EnvelopeCipher(provider)
    provider_version = provider.key_version
    stats = {"rotated": 0, "skipped": 0, "failed": 0}
    async with get_sessionmaker()() as db:
        rows = list(await db.scalars(select(OAuthTokenCache)))
        for row in rows:
            if row.key_version == provider_version and not force:
                stats["skipped"] += 1
                continue
            context = f"token_cache:{row.principal_id}"
            try:
                plaintext = cipher.decrypt(
                    EncryptedBlob(row.ciphertext, row.wrapped_key, row.key_version), context=context
                )
            except Exception as exc:  # report and keep going; the user can re-sign-in
                print(f"failed: principal {row.principal_id}: {exc}", file=sys.stderr)
                stats["failed"] += 1
                continue
            blob = cipher.encrypt(plaintext, context=context)
            row.ciphertext, row.wrapped_key, row.key_version = (
                blob.ciphertext,
                blob.wrapped_key,
                blob.key_version,
            )
            await db.commit()
            stats["rotated"] += 1
    return stats


async def verify_audit_chain() -> tuple[int, int | None]:
    async with get_sessionmaker()() as db:
        rows = list(await db.scalars(select(AuditLog).order_by(AuditLog.id)))
    return len(rows), verify_chain(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("generate-kek", help="print a new key-encryption key")
    rotate = sub.add_parser(
        "rotate-token-keys", help="re-encrypt token caches with the current key"
    )
    rotate.add_argument("--force", action="store_true", help="also re-encrypt rows already current")
    sub.add_parser("verify-audit-chain", help="verify the audit log hash chain")
    args = parser.parse_args(argv)

    if args.command == "generate-kek":
        print(generate_kek_b64())
        return 0
    if args.command == "rotate-token-keys":
        stats = asyncio.run(rotate_token_keys(force=args.force))
        print(" ".join(f"{k}={v}" for k, v in stats.items()))
        return 1 if stats["failed"] else 0
    if args.command == "verify-audit-chain":
        count, broken = asyncio.run(verify_audit_chain())
        if broken is None:
            print(f"audit chain intact ({count} rows)")
            return 0
        print(f"audit chain BROKEN at row id {broken} ({count} rows checked)", file=sys.stderr)
        return 1
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
