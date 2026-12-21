from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    if settings.app_env == "test":
        # Tests run each case in its own event loop; pooled asyncpg connections can't cross loops.
        return create_async_engine(settings.database_url, poolclass=NullPool)
    return create_async_engine(settings.database_url, pool_pre_ping=True, pool_size=10)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request; commit is explicit in the handler."""
    async with get_sessionmaker()() as session:
        await _org_settings(session)
        yield session


async def _org_settings(session: AsyncSession) -> None:
    """Keep this process's copy of the admin console's settings fresh (app.core.org_settings);
    the read transaction is closed before the caller uses the session."""
    from app.core import org_settings

    if await org_settings.refresh(session):
        await session.rollback()


@asynccontextmanager
async def worker_session() -> AsyncIterator[AsyncSession]:
    """Session for Celery tasks. Each task runs its own event loop (asyncio.run), so pooled
    connections cannot be shared across tasks; use a throwaway NullPool engine."""
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            await _org_settings(session)
            yield session
    finally:
        await engine.dispose()
