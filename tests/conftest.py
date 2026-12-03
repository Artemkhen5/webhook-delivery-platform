from collections.abc import AsyncIterator

import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine, async_sessionmaker, AsyncSession

from wdp.api.dependencies import TEST_ACCOUNT_ID
from wdp.core.config import get_settings
from wdp.core.security import generate_secret, encrypt_secret
from wdp.db.base import Base
from wdp.db.models import Account, Endpoint, EndpointSubscription
from wdp.db.session import get_session
from wdp.main import app


@pytest_asyncio.fixture
async def test_engine() -> AsyncIterator[AsyncEngine]:
    test_database_url = get_settings().test_database_url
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


@pytest_asyncio.fixture
async def endpoints(
        test_session_factory: async_sessionmaker[AsyncSession],
        test_account: Account,
) -> list[Endpoint]:
    async with test_session_factory() as session:
        endpoints = [
            Endpoint(
                account_id=TEST_ACCOUNT_ID,
                url=f"http://test-{i}/",
                secret_encrypted=encrypt_secret(generate_secret()),
            )
            for i in range(10)
        ]

        session.add_all(endpoints)
        await session.flush()

        event_types = [
            "order.created",
            "order.updated",
            "payment.failed",
        ]
        subscriptions = [
            EndpointSubscription(
                endpoint_id=endpoint.id,
                event_type=event_type
            )
            for endpoint in endpoints
            for event_type in event_types
        ]
        session.add_all(subscriptions)
        await session.commit()

        return endpoints
