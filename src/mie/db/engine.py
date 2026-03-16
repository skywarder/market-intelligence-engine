import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def build_engine(database_url: str, ssl_ca: str | None = None) -> AsyncEngine:
    connect_args: dict[str, object] = {}
    if ssl_ca:
        ctx = ssl.create_default_context(cafile=ssl_ca)
        connect_args["ssl"] = ctx

    return create_async_engine(
        database_url,
        pool_size=20,
        max_overflow=0,
        pool_timeout=10,
        pool_pre_ping=True,
        connect_args={**connect_args, "command_timeout": 30},
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        from mie.settings import get_settings

        s = get_settings()
        _engine = build_engine(s.database_url, ssl_ca=s.db_ssl_ca)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = build_session_factory(get_engine())
    return _session_factory


async def dispose_engine() -> None:
    """Dispose the global engine's connection pool and reset singletons.

    Must be called from within an active event loop (e.g., at the end of
    ``asyncio.run()``).  This prevents asyncpg "another operation is in
    progress" errors when successive ``asyncio.run()`` calls (as in Celery
    ``-P solo`` tasks) reuse pooled connections bound to a now-closed loop.
    """
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
