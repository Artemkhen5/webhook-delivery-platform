from collections.abc import AsyncIterator

import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine, async_sessionmaker, AsyncSession

from wdp.api.dependencies import TEST_ACCOUNT_ID
from wdp.core.config import get_settings
from wdp.db.base import Base
import wdp.db.models
from wdp.db.models import Account
from wdp.db.session import get_session
from wdp.main import app


@pytest_asyncio.fixture
async def test_engine() -> AsyncIterator[AsyncEngine]:
    test_database_url = get_settings().database_url
    if test_database_url is None:
        raise RuntimeError("Set TEST_DATABASE_URL to run integration tests")

    engine = create_async_engine(
        get_settings().test_database_url,
        pool_pre_ping=True,
    )

    try:
        async with engine.connect() as connection:
            async with connection.begin():
                await connection.run_sync(Base.metadata.drop_all)
                await connection.run_sync(Base.metadata.create_all)

        yield engine

    finally:
        try:
            async with engine.connect() as connection:
                async with connection.begin():
                    await connection.run_sync(Base.metadata.drop_all)
        finally:
            await engine.dispose()


@pytest_asyncio.fixture
async def test_session_factory(
        test_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


@pytest_asyncio.fixture
async def test_account(
        test_session_factory: async_sessionmaker[AsyncSession]
) -> Account:
    async with test_session_factory() as session:
        account = Account(
            id=TEST_ACCOUNT_ID,
            name="Test Account",
            api_key_hash="test-api-key-hash",
        )
        session.add(account)
        await session.commit()
        return account


@pytest_asyncio.fixture
async def client(
        test_session_factory,
        test_account: Account,
) -> AsyncIterator[AsyncClient]:
    async def override_get_session():
        async with test_session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session

    try:
        async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
        ) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_session, None)
