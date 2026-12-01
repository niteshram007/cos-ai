"""Test setup: a real PostgreSQL 16 + pgvector (TEST_DATABASE_URL, or an embedded `pgserver`
instance when unset), fake Redis, and the Alembic schema applied once per session."""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

TEST_TENANT = "11111111-1111-1111-1111-111111111111"
CEO_OID = "22222222-2222-2222-2222-222222222222"
CEO_EMAIL = "ceo@contoso.example"

os.environ.update(
    {
        "APP_ENV": "test",
        "PUBLIC_BASE_URL": "http://testserver",
        "ENTRA_TENANT_ID": TEST_TENANT,
        "ENTRA_CLIENT_ID": "33333333-3333-3333-3333-333333333333",
        "ENTRA_CLIENT_SECRET": "test-secret",
        "TOKEN_ENCRYPTION_KEY": base64.b64encode(b"k" * 32).decode(),
        "SESSION_COOKIE_SECURE": "false",
        "ALLOWED_USER_EMAILS": CEO_EMAIL,
        "REDIS_URL": "redis://fake:6379/0",
        "EMBEDDING_PROVIDER": "local_hash",
        "ANTHROPIC_API_KEY": "test-key",
        # Two-step verification has its own tests (test_mfa.py); off for the rest.
        "MFA_REQUIRED_FOR": "none",
    }
)


def _start_embedded_postgres(tmp_root: Path) -> str:
    import asyncpg
    import pgserver

    server = pgserver.get_server(tmp_root / "pgdata", cleanup_mode="stop")
    host = server.get_uri().split("host=")[1]

    async def prepare() -> None:
        conn = await asyncpg.connect(host=host, user="postgres", database="postgres")
        await conn.execute("DROP DATABASE IF EXISTS cos_test")
        await conn.execute("CREATE DATABASE cos_test")
        await conn.close()

    asyncio.run(prepare())
    return f"postgresql+asyncpg://postgres@/cos_test?host={host}"


def pytest_configure(config: pytest.Config) -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        # Postgres unix-socket paths must not contain spaces, so keep data outside the repo.
        root = Path(tempfile.gettempdir()) / f"cos-pytest-pg-{os.getuid()}"
        root.mkdir(exist_ok=True)
        url = _start_embedded_postgres(root)
    os.environ["DATABASE_URL"] = url

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture
def fake_redis():
    import fakeredis

    return fakeredis.FakeAsyncRedis(decode_responses=True)


@pytest.fixture
async def db() -> AsyncIterator:
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as session:
        yield session


class EnqueueRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, int]] = []

    async def __call__(self, task: str, kwargs: dict, countdown: int) -> None:
        self.calls.append((task, kwargs, countdown))


@pytest.fixture
def enqueue() -> EnqueueRecorder:
    return EnqueueRecorder()


@pytest.fixture
async def client(fake_redis, enqueue) -> AsyncIterator:
    import httpx

    from app.api.v1.webhooks import get_enqueue
    from app.core.redis import get_redis
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_redis] = lambda: fake_redis
    app.dependency_overrides[get_enqueue] = lambda: enqueue
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


@pytest.fixture
async def principal(db):
    from app.auth.principals import upsert_principal

    p = await upsert_principal(
        db,
        tenant_id=TEST_TENANT,
        aad_object_id=f"oid-{uuid.uuid4()}",
        email=CEO_EMAIL,
        display_name="Test CEO",
    )
    await db.commit()
    return p


@pytest.fixture
async def login(client, fake_redis, principal):
    """Authenticate `client` as `principal`; returns the CSRF token."""
    from app.auth.sessions import SessionStore

    session_id, data = await SessionStore(fake_redis, 3600).create(principal.id)
    client.cookies.set("cos_session", session_id)
    return data.csrf_token


@pytest.fixture(autouse=True)
def _microsoft_connected(request, monkeypatch):
    """Most tests exercise Microsoft tools; treat test principals as connected unless marked."""
    if request.node.get_closest_marker("no_microsoft"):
        return

    async def connected(db, principal_id):
        return True

    monkeypatch.setattr("app.api.v1.chat.microsoft_connected", connected)
    monkeypatch.setattr("app.taskengine.runner.microsoft_connected", connected)
