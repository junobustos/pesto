"""Test rate limiting middleware — 429 when usage_logs count exceeds the limit."""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

TENANT_ID = "rate-test-tenant"
API_KEY = "lk_rate_test_key"


def _make_store(recent_count: int = 0, rpm_limit: int | None = None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=(TENANT_ID, 1, rpm_limit))
    store.log_usage = AsyncMock()
    store.count_recent_requests = AsyncMock(return_value=recent_count)
    return store


async def _post_tool(client: AsyncClient) -> int:
    resp = await client.post(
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
            "params": {"name": "add_memory", "arguments": {"content": "test"}},
        },
    )
    return resp.status_code


async def test_request_under_limit_succeeds():
    """Count below global default (60) → request passes through."""
    store = _make_store(recent_count=59)
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.add = AsyncMock()

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            status = await _post_tool(client)

    assert status == 200


async def test_request_at_limit_is_rejected():
    """Count equal to global default (60) → 429."""
    store = _make_store(recent_count=60)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            status = await _post_tool(client)

    assert status == 429


async def test_429_includes_retry_after_header():
    """Rate-limited responses carry Retry-After: 60."""
    store = _make_store(recent_count=100)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": API_KEY,
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "add_memory", "arguments": {"content": "x"}},
                },
            )

    assert resp.status_code == 429
    assert resp.headers.get("retry-after") == "60"


async def test_per_key_limit_overrides_global():
    """Per-key rpm_limit=5 blocks at count=5, below global default of 60."""
    store = _make_store(recent_count=5, rpm_limit=5)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            status = await _post_tool(client)

    assert status == 429


async def test_per_key_limit_none_uses_global_default():
    """Per-key rpm_limit=None falls back to global default (60); count=59 passes."""
    store = _make_store(recent_count=59, rpm_limit=None)
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.add = AsyncMock()

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            status = await _post_tool(client)

    assert status == 200


# ---------------------------------------------------------------------------
# REST endpoints (Depends-based auth) — must be rate-limited too
# ---------------------------------------------------------------------------


async def test_rest_search_at_limit_is_rejected():
    """GET /memories/search at the limit → 429 with Retry-After."""
    store = _make_store(recent_count=60)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get(
                "/memories/search",
                headers={"X-API-Key": API_KEY},
                params={"query": "q"},
            )

    assert resp.status_code == 429
    assert resp.headers.get("retry-after") == "60"


async def test_rest_search_under_limit_succeeds():
    store = _make_store(recent_count=59)
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.retrieve_with_ids = AsyncMock(return_value=[])

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get(
                "/memories/search",
                headers={"X-API-Key": API_KEY},
                params={"query": "q"},
            )

    assert resp.status_code == 200


async def test_rest_per_key_limit_overrides_global():
    """Per-key rpm_limit=5 blocks REST calls at count=5."""
    store = _make_store(recent_count=5, rpm_limit=5)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get("/tenant", headers={"X-API-Key": API_KEY})

    assert resp.status_code == 429


async def test_rest_add_memory_at_limit_is_rejected():
    """POST /memories at the limit → 429; nothing is stored."""
    store = _make_store(recent_count=60)
    app = create_app(store=store)

    mock_base = AsyncMock()

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/memories",
                headers={"X-API-Key": API_KEY},
                json={"content": "x"},
            )

    assert resp.status_code == 429
    mock_base.add.assert_not_awaited()
