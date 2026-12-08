"""MCP-level tenant isolation tests.

Proves that a client authenticated as tenant_a cannot access tenant_b's memories,
even when supplying a crafted agent_id.
"""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app


def _make_store(tenant_id: str, api_key_id: int = 1) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=(tenant_id, api_key_id, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    return store


async def _post_tool(client, tool: str, arguments: dict) -> dict:
    resp = await client.post(
        "/mcp/",
        headers={
            "X-API-Key": "lk_test",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    return resp


async def test_pool_keyed_on_tenant_not_agent_id():
    """The pool must use tenant_id as the isolation boundary.

    A crafted agent_id belonging to tenant_b cannot cause the pool to return
    tenant_b's MemoryBase when the request is authenticated as tenant_a.
    """
    store = _make_store("tenant_a")
    app = create_app(store=store)

    tenant_a_base = AsyncMock()
    tenant_a_base.retrieve = AsyncMock(return_value=["tenant_a memory"])

    tenant_b_base = AsyncMock()
    tenant_b_base.retrieve = AsyncMock(return_value=["tenant_b memory"])

    pool_calls: list[tuple[str, str]] = []

    def mock_pool_get(tid: str, aid: str = "default"):
        pool_calls.append((tid, aid))
        # Always return tenant_a_base regardless of agent_id
        if tid == "tenant_a":
            return tenant_a_base
        return tenant_b_base

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()
        state.pool.get = mock_pool_get

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            # Attempt to use tenant_b's agent_id while authenticated as tenant_a
            await _post_tool(
                client,
                "search_memory",
                {"query": "secret", "agent_id": "tenant_b_agent"},
            )

    # Pool must have been called with tenant_a (the authenticated tenant), not tenant_b
    assert pool_calls, "pool.get was never called"
    for tid, aid in pool_calls:
        assert tid == "tenant_a", (
            f"pool.get called with tenant_id={tid!r}; expected 'tenant_a' — "
            "a crafted agent_id must not change the tenant boundary"
        )

    # tenant_b_base must never have been touched
    tenant_b_base.retrieve.assert_not_awaited()


async def test_add_memory_scoped_to_authenticated_tenant():
    """add_memory must only write to the authenticated tenant's MemoryBase."""
    store = _make_store("tenant_a")
    app = create_app(store=store)

    tenant_a_base = AsyncMock()
    tenant_a_base.add = AsyncMock()

    tenant_b_base = AsyncMock()
    tenant_b_base.add = AsyncMock()

    def mock_pool_get(tid: str, aid: str = "default"):
        if tid == "tenant_a":
            return tenant_a_base
        return tenant_b_base

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()
        state.pool.get = mock_pool_get

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await _post_tool(
                client,
                "add_memory",
                {"content": "should belong to tenant_a only"},
            )

    tenant_a_base.add.assert_awaited_once()
    tenant_b_base.add.assert_not_awaited()
