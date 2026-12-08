"""Removed hosted integrations must not reappear or bypass API-key auth."""

from unittest.mock import AsyncMock

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app


@pytest.fixture
async def runtime_client(monkeypatch):
    # Stale hosted settings must not enable authentication or provisioning.
    monkeypatch.setenv("CLERK_ISSUER", "https://identity.example.invalid")
    monkeypatch.setenv("PESTO_ADMIN_KEY", "synthetic-admin")
    store = AsyncMock()
    store.lookup_api_key.return_value = ("local-tenant", 1, None)
    store.count_recent_requests.return_value = 0
    async with LifespanManager(create_app(store=store)) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            yield client, store


@pytest.mark.parametrize("path", ["/tenant", "/keys", "/namespaces", "/mcp/"])
async def test_bearer_token_alone_cannot_authenticate(runtime_client, path):
    client, store = runtime_client
    response = await client.get(path, headers={"Authorization": "Bearer synthetic"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Missing X-API-Key"
    store.lookup_api_key.assert_not_awaited()


@pytest.mark.parametrize("path", ["/provision", "/viz/config"])
@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_removed_routes_are_not_served(runtime_client, method, path):
    client, store = runtime_client
    response = await client.request(
        method,
        path,
        headers={"X-API-Key": "synthetic-key", "X-Admin-Key": "synthetic-admin"},
    )
    assert response.status_code == 404
    store.create_api_key.assert_not_awaited()


async def test_existing_api_key_still_resolves_its_tenant(runtime_client):
    client, _ = runtime_client
    response = await client.get(
        "/tenant",
        headers={"X-API-Key": "synthetic-key", "Authorization": "Bearer ignored"},
    )
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "local-tenant"
    assert response.json()["key_scope"] == "tenant"
    assert response.json()["agent_id"] is None
