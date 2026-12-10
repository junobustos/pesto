"""Namespace ACL enforcement: read/write grants and open policies.

Covers the access matrix at the REST layer, the MCP tool layer, and the
check_namespace_access helper directly. Store is mocked; the real-Postgres
counterpart lives in test_namespace_access_integration.py.
"""

import uuid
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.access import check_namespace_access
from pesto_server.app import create_app

_NS_ID = str(uuid.uuid4())
_HEADERS = {"X-API-Key": "lk_test"}
_MCP_HEADERS = {
    "X-API-Key": "lk_test",
    "Accept": "application/json, text/event-stream",
}


def _access(
    *,
    read_policy="grant",
    write_policy="grant",
    is_member=False,
    can_read=False,
    can_write=False,
):
    return {
        "read_policy": read_policy,
        "write_policy": write_policy,
        "is_member": is_member,
        "can_read": can_read,
        "can_write": can_write,
    }


def _make_store(access: dict | None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=access)
    return store


async def _request(store, method, url, *, base=None, **kwargs):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        if base is not None:
            from pesto_server.app import get_app_state

            get_app_state().pool.get = lambda tid, aid="default": base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await getattr(client, method)(url, **kwargs)


# ---------------------------------------------------------------------------
# check_namespace_access helper
# ---------------------------------------------------------------------------


async def test_check_access_invalid_uuid():
    store = _make_store(None)
    code = await check_namespace_access(store, "t", "not-a-uuid", "a", "read")
    assert code == "invalid"
    store.get_namespace_access.assert_not_awaited()


async def test_check_access_not_found():
    store = _make_store(None)
    code = await check_namespace_access(store, "t", _NS_ID, "a", "read")
    assert code == "not_found"


async def test_check_access_grant_member_flags_respected():
    store = _make_store(_access(is_member=True, can_read=True, can_write=False))
    assert await check_namespace_access(store, "t", _NS_ID, "a", "read") is None
    assert await check_namespace_access(store, "t", _NS_ID, "a", "write") == "forbidden"


async def test_check_access_open_policy_allows_non_member():
    store = _make_store(_access(read_policy="open", write_policy="open"))
    assert await check_namespace_access(store, "t", _NS_ID, "a", "read") is None
    assert await check_namespace_access(store, "t", _NS_ID, "a", "write") is None


async def test_check_access_mixed_policies_are_independent():
    store = _make_store(_access(read_policy="open", write_policy="grant"))
    assert await check_namespace_access(store, "t", _NS_ID, "a", "read") is None
    assert await check_namespace_access(store, "t", _NS_ID, "a", "write") == "forbidden"


# ---------------------------------------------------------------------------
# REST: POST /memories (write)
# ---------------------------------------------------------------------------


async def test_rest_add_read_only_member_returns_403():
    """A can_read=True, can_write=False grant must NOT allow writes."""
    store = _make_store(_access(is_member=True, can_read=True, can_write=False))
    resp = await _request(
        store,
        "post",
        "/memories",
        headers=_HEADERS,
        json={"content": "x", "agent_id": "reader", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 403
    assert "write access" in resp.json()["detail"]


async def test_rest_add_open_write_policy_allows_non_member():
    store = _make_store(_access(write_policy="open"))
    base = AsyncMock()
    resp = await _request(
        store,
        "post",
        "/memories",
        base=base,
        headers=_HEADERS,
        json={"content": "x", "agent_id": "anyone", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 202
    base.add.assert_awaited_once_with(
        "x",
        namespace_id=_NS_ID,
        session_id=None,
        source="rest",
        api_key_id=1,
    )


async def test_rest_add_unknown_namespace_returns_404():
    store = _make_store(None)
    resp = await _request(
        store,
        "post",
        "/memories",
        headers=_HEADERS,
        json={"content": "x", "agent_id": "a", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 404


async def test_rest_add_invalid_namespace_uuid_returns_422():
    store = _make_store(None)
    resp = await _request(
        store,
        "post",
        "/memories",
        headers=_HEADERS,
        json={"content": "x", "agent_id": "a", "namespace_id": "bogus"},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# REST: GET /memories/search and GET /memories (read)
# ---------------------------------------------------------------------------


async def test_rest_search_non_member_returns_403():
    store = _make_store(_access())
    resp = await _request(
        store,
        "get",
        "/memories/search",
        headers=_HEADERS,
        params={"query": "q", "agent_id": "outsider", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 403
    assert "read access" in resp.json()["detail"]


async def test_rest_search_member_with_can_read_succeeds():
    store = _make_store(_access(is_member=True, can_read=True))
    base = AsyncMock()
    base.retrieve_with_ids = AsyncMock(return_value=[])
    resp = await _request(
        store,
        "get",
        "/memories/search",
        base=base,
        headers=_HEADERS,
        params={"query": "q", "agent_id": "reader", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 200
    base.retrieve_with_ids.assert_awaited_once_with(
        "q", top_k=5, namespace_id=_NS_ID, session_id=None
    )


async def test_rest_search_member_without_can_read_returns_403():
    """A write-only grant must NOT allow reads."""
    store = _make_store(_access(is_member=True, can_read=False, can_write=True))
    resp = await _request(
        store,
        "get",
        "/memories/search",
        headers=_HEADERS,
        params={"query": "q", "agent_id": "writer", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 403


async def test_rest_search_open_read_policy_allows_non_member():
    store = _make_store(_access(read_policy="open"))
    base = AsyncMock()
    base.retrieve_with_ids = AsyncMock(return_value=[])
    resp = await _request(
        store,
        "get",
        "/memories/search",
        base=base,
        headers=_HEADERS,
        params={"query": "q", "agent_id": "anyone", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 200


async def test_rest_search_without_namespace_skips_check():
    store = _make_store(None)
    base = AsyncMock()
    base.retrieve_with_ids = AsyncMock(return_value=[])
    resp = await _request(
        store,
        "get",
        "/memories/search",
        base=base,
        headers=_HEADERS,
        params={"query": "q"},
    )
    assert resp.status_code == 200
    store.get_namespace_access.assert_not_awaited()


async def test_rest_list_memories_non_member_returns_403():
    store = _make_store(_access())
    resp = await _request(
        store,
        "get",
        "/memories",
        headers=_HEADERS,
        params={"agent_id": "outsider", "namespace_id": _NS_ID},
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------


def _mcp_call(tool: str, arguments: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }


async def test_mcp_add_memory_read_only_member_gets_error():
    store = _make_store(_access(is_member=True, can_read=True, can_write=False))
    base = AsyncMock()
    resp = await _request(
        store,
        "post",
        "/mcp/",
        base=base,
        headers=_MCP_HEADERS,
        json=_mcp_call(
            "add_memory",
            {"content": "x", "agent_id": "reader", "namespace_id": _NS_ID},
        ),
    )
    assert resp.status_code == 200
    assert "does not have write access" in resp.text
    base.add.assert_not_awaited()


async def test_mcp_search_memory_non_member_gets_tool_error():
    store = _make_store(_access())
    base = AsyncMock()
    base.retrieve_with_ids = AsyncMock(
        return_value=[{"id": 1, "text": "should not appear"}]
    )
    resp = await _request(
        store,
        "post",
        "/mcp/",
        base=base,
        headers=_MCP_HEADERS,
        json=_mcp_call(
            "search_memory",
            {"query": "q", "agent_id": "outsider", "namespace_id": _NS_ID},
        ),
    )
    assert resp.status_code == 200
    assert "does not have read access" in resp.text
    assert "should not appear" not in resp.text
    base.retrieve_with_ids.assert_not_awaited()


async def test_mcp_search_memory_open_namespace_succeeds():
    store = _make_store(_access(read_policy="open"))
    base = AsyncMock()
    base.retrieve_with_ids = AsyncMock(
        return_value=[{"id": 1, "text": "shared memory"}]
    )
    resp = await _request(
        store,
        "post",
        "/mcp/",
        base=base,
        headers=_MCP_HEADERS,
        json=_mcp_call(
            "search_memory",
            {"query": "q", "agent_id": "anyone", "namespace_id": _NS_ID},
        ),
    )
    assert resp.status_code == 200
    assert "shared memory" in resp.text
