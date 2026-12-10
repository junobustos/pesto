"""Verify tenant_id propagates from auth middleware to MCP tool handlers.

Uses mock store injected via create_app(store=mock_store).
Does NOT require DATABASE_URL.
"""

import hashlib
import json
from unittest.mock import AsyncMock

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

TENANT_ID = "ctx-test-tenant"
API_KEY = "lk_context_test_key"
KEY_HASH = hashlib.sha256(API_KEY.encode()).hexdigest()


@pytest.fixture
def mock_store():
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=(TENANT_ID, 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    return store


async def _mcp_tool_call(
    client: AsyncClient,
    tool_name: str,
    arguments: dict,
) -> dict:
    """Send MCP tools/call request, return parsed result.

    In stateless mode the server starts pre-initialized, so no prior
    initialize handshake or session ID is needed.
    """
    resp = await client.post(
        "/mcp/",
        headers={
            "X-API-Key": API_KEY,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
            },
        },
    )
    assert resp.status_code == 200, f"Tool call failed: {resp.status_code} {resp.text}"

    content_type = resp.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        data_lines = [
            line.removeprefix("data: ")
            for line in resp.text.splitlines()
            if line.startswith("data: ")
        ]
        assert data_lines, f"No data in SSE response: {resp.text}"
        return json.loads(data_lines[-1])
    return resp.json()


async def test_tenant_id_propagates_to_add_memory(mock_store):
    """The add_memory tool handler must receive the correct tenant_id from auth,
    not None and not 'default'."""

    app = create_app(store=mock_store)
    captured_tenant_ids = []

    mock_base = AsyncMock()
    mock_base.add = AsyncMock()
    mock_base.retrieve = AsyncMock(return_value=[])

    # LifespanManager triggers ASGI lifespan (startup/shutdown),
    # which initializes both our AppState and FastMCP's session manager.
    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()

        def tracking_get(tenant_id, agent_id="default"):
            captured_tenant_ids.append(tenant_id)
            return mock_base

        state.pool.get = tracking_get

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await _mcp_tool_call(
                client,
                "add_memory",
                {"content": "test memory from context propagation"},
            )

    # The critical assertion: tenant_id must be from auth, not None
    assert len(captured_tenant_ids) >= 1, "pool.get was never called"
    assert captured_tenant_ids[0] == TENANT_ID, (
        f"Expected tenant_id={TENANT_ID!r}, "
        f"got {captured_tenant_ids[0]!r}. "
        "Context var propagation failed across ASGI boundary."
    )

    mock_base.add.assert_awaited_once_with(
        "test memory from context propagation",
        namespace_id=None,
        session_id=None,
        source="add_memory",
        provenance=None,
        api_key_id=1,
    )
    mock_store.lookup_api_key.assert_awaited_with(KEY_HASH)
