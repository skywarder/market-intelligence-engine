import asyncio
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from testcontainers.postgres import PostgresContainer

from mie.db.models import Base
from mie.db.repositories.config import ConfigRepository


@pytest.fixture(scope="session")
def postgres_container() -> Iterator[PostgresContainer]:
    with PostgresContainer("pgvector/pgvector:pg15") as pg:
        yield pg


@pytest.fixture(scope="session")
def postgres_url(postgres_container: PostgresContainer) -> str:
    url = postgres_container.get_connection_url()
    return url.replace("psycopg2", "asyncpg")


@pytest.fixture(scope="session", autouse=True)
def create_tables(postgres_url: str) -> Iterator[None]:
    """Create all tables once per session using a dedicated engine."""

    async def _setup() -> None:
        engine = create_async_engine(postgres_url)
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    async def _teardown() -> None:
        engine = create_async_engine(postgres_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    asyncio.run(_setup())
    yield
    asyncio.run(_teardown())


@pytest.fixture
async def session(postgres_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(postgres_url, pool_size=5, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
        # Roll back any uncommitted changes
        await session.rollback()
        # Clean all tables after each test
        async with factory() as cleanup:
            for table in reversed(Base.metadata.sorted_tables):
                await cleanup.execute(table.delete())
            await cleanup.commit()
    await engine.dispose()


@pytest.fixture(autouse=True)
def clear_config_cache() -> None:
    ConfigRepository.clear_cache()


@pytest.fixture(autouse=True)
def leadgen_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the LeadGen outbox off by default, independent of any local ``.env``."""
    monkeypatch.setattr(
        "mie.outbox.emit.get_settings", lambda: SimpleNamespace(leadgen_events_url="")
    )
