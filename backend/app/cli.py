"""Operational commands: `python -m app.cli <command>`.

generate-kek          Print a new base64 32-byte key-encryption key.
rotate-token-keys     Re-encrypt every stored OAuth token cache with the current key version.
                      Old local keys: TOKEN_ENCRYPTION_PREVIOUS_KEYS="v1:<b64>,v0:<b64>".
                      With Key Vault, older key versions are unwrapped by the vault itself.
verify-audit-chain    Check the audit log hash chain; exit code 1 if it is broken.
login-link --email X  Print a single-use sign-in link (10 minutes; needs LINK_LOGIN_ENABLED=true).
set-password --email X  Set a sign-in password (typed hidden, or one line on stdin).
encrypt-documents     Encrypt stored document files written before encryption at rest (and
                      re-encrypt every file with --rotate, after changing the key).
reset-mfa --email X   Remove a user's two-step verification (they set it up again at sign-in).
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


async def make_login_link(email: str) -> str:
    from app.auth.access import is_bootstrap_admin, normalise
    from app.auth.login_links import create_login_link
    from app.core.redis import get_redis
    from app.db.models import AccessGrant

    settings = get_settings()
    if not settings.link_login_enabled:
        raise SystemExit("Sign-in links are off. Set LINK_LOGIN_ENABLED=true and restart the API.")
    address = normalise(email)
    async with get_sessionmaker()() as db:
        grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == address))
    allowed = is_bootstrap_admin(settings, address) or (
        grant is not None and grant.status in ("active", "invited")
    )
    if not allowed:
        raise SystemExit(f"{address} has no access. Add them on the Admin page first.")
    token = await create_login_link(get_redis(), address)
    return f"{settings.public_base_url.rstrip('/')}/api/v1/auth/link?token={token}"


async def set_password(email: str, password: str) -> str:
    from datetime import datetime, timezone

    from app.audit.writer import write_audit
    from app.auth.access import is_bootstrap_admin, normalise
    from app.auth.passwords import hash_password
    from app.db.models import AccessGrant

    settings = get_settings()
    address = normalise(email)
    hashed = hash_password(password, email=address)
    async with get_sessionmaker()() as db:
        grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == address))
        if grant is None:
            if not is_bootstrap_admin(settings, address):
                raise SystemExit(
                    f"{address} has no access entry. Add them on the Admin page first."
                )
            grant = AccessGrant(email=address, role="admin", status="invited", source="config")
            db.add(grant)
        grant.password_hash = hashed
        grant.password_changed_at = datetime.now(timezone.utc)
        await write_audit(
            db, action="admin.password_set_cli", actor_type="system", actor_id="cli", target=address
        )
        await db.commit()
    note = "" if settings.password_login_enabled else " (PASSWORD_LOGIN_ENABLED is off)"
    return f"Password set for {address}{note}."


def _read_password() -> str:
    import getpass

    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("New password: ")
    if getpass.getpass("Repeat it: ") != first:
        raise SystemExit("The passwords did not match.")
    return first


async def verify_audit_chain() -> tuple[int, int | None]:
    async with get_sessionmaker()() as db:
        rows = list(await db.scalars(select(AuditLog).order_by(AuditLog.id)))
    return len(rows), verify_chain(rows)


async def encrypt_documents(*, rotate: bool = False) -> dict[str, int]:
    from app.db.models import Document
    from app.documents import service

    stats = {"encrypted": 0, "skipped": 0, "missing": 0, "failed": 0}
    async with get_sessionmaker()() as db:
        docs = list(await db.scalars(select(Document)))
    for doc in docs:
        try:
            path = service.file_path(doc)
            raw = path.read_bytes()
        except (OSError, service.DocumentError):
            stats["missing"] += 1
            continue
        if service.is_sealed(raw) and not rotate:
            stats["skipped"] += 1
            continue
        try:
            data = service.unseal(doc.storage_key, raw)
            await service.write_file(doc.storage_key, data)
            stats["encrypted"] += 1
        except Exception as exc:  # noqa: BLE001 - report and continue
            print(f"failed: document {doc.id}: {type(exc).__name__}", file=sys.stderr)
            stats["failed"] += 1
    return stats


async def reset_mfa(email: str) -> str:
    from app.auth.access import normalise
    from app.auth.mfa import disable_mfa
    from app.db.models import AccessGrant

    async with get_sessionmaker()() as db:
        grant = await db.scalar(select(AccessGrant).where(AccessGrant.email == normalise(email)))
        if grant is None:
            raise SystemExit("no such user")
        disable_mfa(grant)
        await db.commit()
    return "two-step verification removed"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("generate-kek", help="print a new key-encryption key")
    rotate = sub.add_parser(
        "rotate-token-keys", help="re-encrypt token caches with the current key"
    )
    rotate.add_argument("--force", action="store_true", help="also re-encrypt rows already current")
    sub.add_parser("verify-audit-chain", help="verify the audit log hash chain")
    link = sub.add_parser("login-link", help="print a single-use sign-in link")
    link.add_argument("--email", required=True)
    setpw = sub.add_parser("set-password", help="set a sign-in password (prompted, hidden)")
    setpw.add_argument("--email", help="asked for when omitted")
    enc = sub.add_parser("encrypt-documents", help="encrypt stored document files")
    enc.add_argument("--rotate", action="store_true", help="also re-encrypt encrypted files")
    rmfa = sub.add_parser("reset-mfa", help="remove a user's two-step verification")
    rmfa.add_argument("--email", help="asked for when omitted")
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
    if args.command == "set-password":
        from app.auth.passwords import WeakPassword

        try:
            email = args.email or input("Email: ").strip()
            print(asyncio.run(set_password(email, _read_password())))
        except WeakPassword as exc:
            raise SystemExit(f"Password not accepted: {exc}") from exc
        return 0
    if args.command == "login-link":
        print(asyncio.run(make_login_link(args.email)))
        print("Valid for 10 minutes, works once.", file=sys.stderr)
        return 0
    if args.command == "encrypt-documents":
        stats = asyncio.run(encrypt_documents(rotate=args.rotate))
        print(" ".join(f"{k}={v}" for k, v in stats.items()))
        return 1 if stats["failed"] else 0
    if args.command == "reset-mfa":
        email = args.email or input("Email: ").strip()
        print(asyncio.run(reset_mfa(email)))
        return 0
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
