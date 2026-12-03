from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.engine import url
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from wdp.api.dependencies import TEST_ACCOUNT_ID
from wdp.db.models import Endpoint, EndpointSubscription, Account


@pytest.mark.asyncio
async def test_create_endpoint(
        client: AsyncClient,
        test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    url = "https://crm.example.com/webhooks"
    events = ["order.created", "order.updated"]
    response = await client.post(
        "/api/v1/endpoints/",
        json={
            "url": url,
            "event_types": events,
        }
    )

    assert response.status_code == 201
    body = response.json()

    assert body["secret"]
    assert body["url"] == url
    assert set(body["event_types"]) == {"order.created", "order.updated"}

    endpoint_id = UUID(body["id"])

    async with test_session_factory() as session:
        endpoint = await session.get(Endpoint, endpoint_id)

        assert endpoint is not None
        assert endpoint.account_id == TEST_ACCOUNT_ID
        assert endpoint.url == body["url"]
        assert endpoint.secret_encrypted != body["secret"]

        result = await session.scalars(
            select(EndpointSubscription.event_type).where(
                EndpointSubscription.endpoint_id == endpoint_id
            )
        )
        saved_event_types = set(result.all())

    assert saved_event_types == {"order.created", "order.updated"}


@pytest.mark.asyncio
async def test_cannot_create_with_existing_url(
        client: AsyncClient,
        endpoints: list[Endpoint],
) -> None:
    endpoint = endpoints[0]

    response = await client.post(
        "/api/v1/endpoints/",
        json={
            "url": str(endpoint.url),
            "event_types": ["order.created", "order.updated"],
        }
    )

    assert response.status_code == 409
    body = response.json()
    assert body["detail"] == "Endpoint already exists"


@pytest.mark.asyncio
async def test_get_endpoints_with_pagination(
        client: AsyncClient,
        endpoints: list[Endpoint],
) -> None:
    first_response = await client.get(
        "/api/v1/endpoints/",
        params={"limit": 5, "offset": 0},
    )
    second_response = await client.get(
        "/api/v1/endpoints/",
        params={"limit": 5, "offset": 5},
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200

    first_page = first_response.json()["endpoints"]
    second_page = second_response.json()["endpoints"]

    assert len(first_page) == 5
    assert len(second_page) == 5

    first_ids = {item["id"] for item in first_page}
    second_ids = {item["id"] for item in second_page}
    expected_ids = {str(endpoint.id) for endpoint in endpoints}

    assert first_ids.isdisjoint(second_ids)
    assert first_ids | second_ids == expected_ids
    assert all("secret" not in item for item in first_page + second_page)


@pytest.mark.asyncio
async def test_partial_endpoint_edit(
        client: AsyncClient,
        test_session_factory: async_sessionmaker[AsyncSession],
        endpoints: list[Endpoint],
) -> None:
    endpoint = endpoints[0]

    async with test_session_factory() as session:
        saved_endpoint = await session.get(Endpoint, endpoint.id)
        assert saved_endpoint is not None

        saved_endpoint.is_active = False
        await session.commit()

    response = await client.patch(
        f"/api/v1/endpoints/{endpoint.id}",
        json={
            "url": "https://test-url.com",
        }
    )

    body = response.json()
    assert response.status_code == 200
    assert body["url"] == "https://test-url.com/"
    assert body["is_active"] == False


@pytest.mark.asyncio
async def test_cannot_update_another_accounts_endpoint(
        client: AsyncClient,
        test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with test_session_factory() as session:
        other_account = Account(
            name="Other account",
            api_key_hash="other-test-hash",
        )
        session.add(other_account)
        await session.flush()

        endpoint = Endpoint(
            account_id=other_account.id,
            url="https://other.example.com/webhook/",
            secret_encrypted="test-encrypted-secret",
        )
        session.add(endpoint)
        await session.commit()
        endpoint_id = endpoint.id

    response = await client.patch(
        f"/api/v1/endpoints/{endpoint_id}",
        json={"is_active": False},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Endpoint not found"

    async with test_session_factory() as session:
        saved_endpoint = await session.get(Endpoint, endpoint_id)

    assert saved_endpoint is not None
    assert saved_endpoint.is_active is True


@pytest.mark.asyncio
async def test_update_nonexistent_endpoint_returns_404(
        client: AsyncClient,
) -> None:
    response = await client.patch(
        f"/api/v1/endpoints/{uuid4()}",
        json={"is_active": False},
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_sync_subscriptions_on_update(
        client: AsyncClient,
        test_session_factory: async_sessionmaker[AsyncSession],
        endpoints: list[Endpoint],
) -> None:
    endpoint = endpoints[0]
    expected_types = {
        "order.created",
        "order.updated",
        "payment.accepted",
    }

    response = await client.patch(
        f"/api/v1/endpoints/{endpoint.id}",
        json={
            "event_types": ["order.created", "order.updated", "payment.accepted"],
        }
    )

    body = response.json()
    assert response.status_code == 200
    assert set(body["event_types"]) == expected_types

    async with test_session_factory() as session:
        result = await session.scalars(
            select(EndpointSubscription.event_type).where(
                EndpointSubscription.endpoint_id == endpoint.id
            )
        )
        saved_types = set(result.all())

    assert saved_types == expected_types


@pytest.mark.asyncio
async def test_soft_delete_endpoint(
        client: AsyncClient,
        test_session_factory: async_sessionmaker[AsyncSession],
        endpoints: list[Endpoint],
) -> None:
    endpoint = endpoints[0]

    response = await client.delete(
        f"/api/v1/endpoints/{endpoint.id}",
    )
    assert response.status_code == 200

    body = response.json()
    assert body["message"] == f"Endpoint with id = {endpoint.id} deactivated."

    async with test_session_factory() as session:
        saved_endpoint = await session.get(Endpoint, endpoint.id)

    assert saved_endpoint is not None
    assert saved_endpoint.is_active is False
