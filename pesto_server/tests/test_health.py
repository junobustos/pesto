"""Test GET /health endpoint."""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app


async def test_health_returns_ok():
    mock_store = AsyncMock()
    app = create_app(store=mock_store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            resp = await client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
