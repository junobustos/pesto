"""Test that usage logging fires after successful tool calls and not on auth failure."""

import asyncio
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

TENANT_ID = "log-test-tenant"
API_KEY = "lk_log_test_key"


def _make_store(tenant_id: str | None = TENANT_ID, api_key_id: int = 42) -> AsyncMock:
    store = AsyncMock()
    result = (tenant_id, api_key_id, None) if tenant_id is not None else None
    store.lookup_api_key = AsyncMock(return_value=result)
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    return store


async def test_log_usage_called_after_add_memory():
    """log_usage is called after a successful add_memory tool call."""
    store = _make_store()
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.add = AsyncMock()

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": API_KEY,
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_memory",
                        "arguments": {"content": "test memory"},
                    },
                },
            )
            # Yield to let the fire-and-forget task execute
            await asyncio.sleep(0)

    store.log_usage.assert_awaited_once_with(TENANT_ID, "add_memory", 42)


async def test_log_usage_called_after_search_memory():
    """log_usage is called after a successful search_memory tool call."""
    store = _make_store()
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.retrieve = AsyncMock(return_value=["result"])

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": API_KEY,
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "search_memory",
                        "arguments": {"query": "test"},
                    },
                },
            )
            await asyncio.sleep(0)

    store.log_usage.assert_awaited_once_with(TENANT_ID, "search_memory", 42)


async def test_log_usage_not_called_on_auth_failure():
    """log_usage is never called when auth fails (401)."""
    store = _make_store(tenant_id=None)  # lookup returns None → 401
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": "lk_bad_key",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_memory",
                        "arguments": {"content": "test"},
                    },
                },
            )
            assert resp.status_code == 401

    store.log_usage.assert_not_awaited()
