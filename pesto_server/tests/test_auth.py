"""Test API key authentication middleware."""

import hashlib
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app


def _make_store(tenant_id: str | None = None, api_key_id: int = 1) -> AsyncMock:
    """Create a mock store. lookup_api_key returns 3-tuple or None."""
    store = AsyncMock()
    result = (tenant_id, api_key_id, None) if tenant_id is not None else None
    store.lookup_api_key = AsyncMock(return_value=result)
    store.count_recent_requests = AsyncMock(return_value=0)
    return store


async def _client(app):
    """Async context manager: LifespanManager + AsyncClient."""

    class _Ctx:
        async def __aenter__(self):
            self._lm = LifespanManager(app)
            self._manager = await self._lm.__aenter__()
            self._client = AsyncClient(
                transport=ASGITransport(app=self._manager.app),
                base_url="http://test",
            )
            return await self._client.__aenter__()

        async def __aexit__(self, *exc):
            await self._client.__aexit__(*exc)
            await self._lm.__aexit__(*exc)

    return _Ctx()


async def test_authenticate_valid_key():
    store = _make_store("test-tenant")
    app = create_app(store=store)
    async with await _client(app) as client:
        resp = await client.get("/mcp/", headers={"X-API-Key": "lk_test_key"})

    # MCP endpoint may return 404/405 since tools may not match GET,
    # but it should NOT be 401 — auth passed.
    assert resp.status_code != 401
    expected_hash = hashlib.sha256(b"lk_test_key").hexdigest()
    store.lookup_api_key.assert_awaited_once_with(expected_hash)


async def test_authenticate_missing_header():
    store = _make_store("test-tenant")
    app = create_app(store=store)
    async with await _client(app) as client:
        resp = await client.get("/mcp/")

    assert resp.status_code == 401
    assert "Missing" in resp.json()["detail"]


async def test_authenticate_invalid_key():
    store = _make_store(None)
    app = create_app(store=store)
    async with await _client(app) as client:
        resp = await client.get("/mcp/", headers={"X-API-Key": "lk_bad_key"})

    assert resp.status_code == 401
    assert "Invalid" in resp.json()["detail"]


async def test_revoked_key_returns_401():
    """A revoked key (lookup returns None) is indistinguishable from invalid."""
    store = _make_store(None)  # None simulates revoked (revoked_at IS NOT NULL)
    app = create_app(store=store)
    async with await _client(app) as client:
        resp = await client.get("/mcp/", headers={"X-API-Key": "lk_revoked_key"})

    assert resp.status_code == 401
    assert "Invalid" in resp.json()["detail"]


async def test_health_does_not_require_auth():
    """GET /health should work without any API key."""
    store = _make_store("test-tenant")
    app = create_app(store=store)
    async with await _client(app) as client:
        resp = await client.get("/health")

    assert resp.status_code == 200
    store.lookup_api_key.assert_not_awaited()
