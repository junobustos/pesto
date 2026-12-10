"""Tests for MCP tools and user-facing REST endpoints."""

import uuid
from unittest.mock import AsyncMock, patch

import pytest
from asgi_lifespan import LifespanManager
from fastmcp.exceptions import ToolError
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app
from pesto_server.tool_impls import (
    DOCUMENT_BATCH_MAX,
    MEMORY_BATCH_MAX,
    add_documents_impl,
    add_memories_batch_impl,
    add_memory_impl,
    create_namespace_impl,
    dream_impl,
    list_namespaces_impl,
    search_memory_impl,
)


def _make_mock_state():
    """Create a mock AppState with a mock pool."""
    mock_base = AsyncMock()
    mock_base.add = AsyncMock()
    mock_base.retrieve_with_ids = AsyncMock(
        return_value=[
            {"id": 1, "text": "memory one"},
            {"id": 2, "text": "memory two"},
        ]
    )

    mock_pool = AsyncMock()
    mock_pool.get = lambda tid, aid="default": mock_base

    mock_state = AsyncMock()
    mock_state.pool = mock_pool

    return mock_state, mock_base


async def test_dream_impl_returns_report():
    """dream_impl delegates to base.dream and returns its report dict."""
    mock_state, mock_base = _make_mock_state()
    mock_base.dream = AsyncMock(
        return_value={"gists_created": 2, "memories_demoted": 5, "links_added": 1}
    )
    store = AsyncMock()
    store.log_usage = AsyncMock()

    report = await dream_impl(
        store, mock_state.pool, "t1", 1, agent_id="a1", namespace_id=None
    )

    assert report["gists_created"] == 2
    mock_base.dream.assert_awaited_once_with(namespace_id=None)


async def test_dream_impl_threads_session_id_into_trace():
    """dream follows the surface-wide session_id convention (LIT-039): the
    one tool that removes memories from retrieval must be correlatable to a
    client session in the audit trail."""
    mock_state, mock_base = _make_mock_state()
    mock_base.dream = AsyncMock(return_value={"gists_created": 0})
    store = AsyncMock()
    store.log_usage = AsyncMock()

    with patch("pesto_server.tool_impls.emit_trace") as trace:
        await dream_impl(
            store,
            mock_state.pool,
            "t1",
            1,
            agent_id="a1",
            namespace_id=None,
            session_id="sess-42",
        )

    assert trace.call_args.kwargs["session_id"] == "sess-42"


async def test_dream_impl_blocks_without_namespace_write_access():
    """A namespace dream requires write access; denial returns an error dict and
    never runs the pass."""
    mock_state, mock_base = _make_mock_state()
    mock_base.dream = AsyncMock()
    store = AsyncMock()
    # no grant → check_namespace_access denies
    store.get_namespace_access = AsyncMock(
        return_value={
            "read_policy": "grant",
            "write_policy": "grant",
            "can_read": False,
            "can_write": False,
        }
    )
    store.log_usage = AsyncMock()

    ns = str(uuid.uuid4())
    result = await dream_impl(
        store, mock_state.pool, "t1", 1, agent_id="a1", namespace_id=ns
    )

    assert "error" in result
    mock_base.dream.assert_not_awaited()


async def test_add_memory_calls_base_add():
    """Verify add_memory tool calls base.add with the content."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.add = AsyncMock()

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()
        state.pool.get = lambda tid, aid="default": mock_base

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": "lk_test",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_memory",
                        "arguments": {"content": "I learned Python today"},
                    },
                },
            )

    mock_base.add.assert_awaited_once_with(
        "I learned Python today",
        namespace_id=None,
        session_id=None,
        source="add_memory",
        provenance=None,
        api_key_id=1,
    )


async def test_search_memory_returns_results():
    """Verify search_memory tool calls base.retrieve."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.retrieve_with_ids = AsyncMock(
        return_value=[{"id": 1, "text": "memory one"}]
    )

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()
        state.pool.get = lambda tid, aid="default": mock_base

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": "lk_test",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "search_memory",
                        "arguments": {"query": "Python", "top_k": 3},
                    },
                },
            )

    mock_base.retrieve_with_ids.assert_awaited_once_with(
        "Python", top_k=3, namespace_id=None, session_id=None
    )


async def test_add_memory_uses_agent_id():
    """Verify add_memory passes agent_id to pool.get."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    app = create_app(store=store)

    calls = []
    mock_base = AsyncMock()
    mock_base.add = AsyncMock()

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()
        state.pool.get = lambda tid, aid="default": (
            calls.append((tid, aid)) or mock_base
        )

        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            await client.post(
                "/mcp/",
                headers={
                    "X-API-Key": "lk_test",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_memory",
                        "arguments": {
                            "content": "test",
                            "agent_id": "my-agent",
                        },
                    },
                },
            )

    assert ("test-tenant", "my-agent") in calls


async def test_add_documents_calls_base_add_document_per_doc():
    """Verify the add_documents MCP tool enqueues each document over /mcp."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.add_document = AsyncMock()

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
                    "X-API-Key": "lk_test",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_documents",
                        "arguments": {"documents": ["doc one", "doc two"]},
                    },
                },
            )

    assert mock_base.add_document.await_count == 2
    mock_base.add_document.assert_any_await(
        "doc one",
        namespace_id=None,
        session_id=None,
        source="add_documents",
        provenance=None,
        api_key_id=1,
    )


async def test_add_memories_batch_calls_base_add_many():
    """Verify the add_memories_batch MCP tool calls base.add_many over /mcp."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.add_many = AsyncMock(return_value=2)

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
                    "X-API-Key": "lk_test",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_memories_batch",
                        "arguments": {"contents": ["m one", "m two"]},
                    },
                },
            )

    mock_base.add_many.assert_awaited_once_with(
        ["m one", "m two"],
        namespace_id=None,
        session_id=None,
        source="add_memories_batch",
        provenance=None,
        api_key_id=1,
    )


# ---------------------------------------------------------------------------
# Shared tool-impl tests (transport-agnostic — exercised by both HTTP & stdio)
# ---------------------------------------------------------------------------


def _impl_deps(*, retrieve=None):
    """Mock (store, pool, base) for calling *_impl functions directly."""
    base = AsyncMock()
    base.add = AsyncMock()
    base.add_document = AsyncMock()

    def _count(
        contents,
        namespace_id=None,
        session_id=None,
        source=None,
        provenance=None,
        api_key_id=None,
    ):
        return len(contents)

    base.add_many = AsyncMock(side_effect=_count)
    base.retrieve_with_ids = AsyncMock(
        return_value=(
            [{"id": i, "text": t} for i, t in enumerate(retrieve, start=1)]
            if retrieve is not None
            else []
        )
    )

    pool = AsyncMock()
    pool.get = lambda tid, aid="default": base

    store = AsyncMock()
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=None)
    return store, pool, base


async def test_add_memory_impl_queues_and_confirms():
    store, pool, base = _impl_deps()
    result = await add_memory_impl(store, pool, "t", 1, "hello")
    base.add.assert_awaited_once_with(
        "hello",
        namespace_id=None,
        session_id=None,
        source="add_memory",
        provenance=None,
        api_key_id=1,
    )
    assert "tenant=t" in result and "agent=default" in result


async def test_add_memory_impl_accepts_valid_provenance():
    """ADR-017: a provenance dict is validated into the model and passed on."""
    store, pool, base = _impl_deps()
    result = await add_memory_impl(
        store,
        pool,
        "t",
        1,
        "lidar saw a wall",
        provenance={
            "source_type": "sensor",
            "source_id": "lidar-1",
            "confidence": 0.85,
        },
    )
    assert not result.startswith("Error")
    prov = base.add.await_args.kwargs["provenance"]
    assert prov is not None
    assert prov.source_type == "sensor"
    assert prov.source_id == "lidar-1"
    assert prov.confidence == 0.85


async def test_add_memory_impl_rejects_invalid_provenance():
    """Out-of-range confidence is refused before anything is queued."""
    store, pool, base = _impl_deps()
    result = await add_memory_impl(
        store, pool, "t", 1, "hello", provenance={"confidence": 1.5}
    )
    assert result.startswith("Error: invalid provenance")
    base.add.assert_not_awaited()


async def test_search_memory_impl_returns_results():
    store, pool, base = _impl_deps(retrieve=["a", "b"])
    result = await search_memory_impl(store, pool, "t", 1, "q", top_k=3)
    base.retrieve_with_ids.assert_awaited_once_with(
        "q", top_k=3, namespace_id=None, session_id=None
    )
    assert result == ["a", "b"]


async def test_search_memory_impl_include_provenance_prefixes_claims():
    """ADR-017: opt-in provenance prefix; results with no claim get none."""
    store, pool, base = _impl_deps()
    base.retrieve_with_ids = AsyncMock(
        return_value=[
            {
                "id": 1,
                "text": "wall ahead",
                "source_type": "sensor",
                "confidence": 0.85,
                "verified": True,
            },
            {"id": 2, "text": "no claim here"},
        ]
    )
    result = await search_memory_impl(store, pool, "t", 1, "q", include_provenance=True)
    assert result == [
        "[source=sensor confidence=0.85 verified] wall ahead",
        "no claim here",
    ]


async def test_search_memory_impl_provenance_off_by_default():
    store, pool, base = _impl_deps()
    base.retrieve_with_ids = AsyncMock(
        return_value=[
            {"id": 1, "text": "wall ahead", "source_type": "sensor", "confidence": 0.85}
        ]
    )
    result = await search_memory_impl(store, pool, "t", 1, "q")
    assert result == ["wall ahead"]


async def test_add_documents_impl_enqueues_each_document():
    store, pool, base = _impl_deps()
    result = await add_documents_impl(store, pool, "t", None, ["d1", "d2", "d3"])
    assert base.add_document.await_count == 3
    base.add_document.assert_any_await(
        "d1",
        namespace_id=None,
        session_id=None,
        source="add_documents",
        provenance=None,
        api_key_id=None,
    )
    assert "Queued 3 documents" in result


async def test_add_documents_impl_rejects_empty():
    store, pool, base = _impl_deps()
    result = await add_documents_impl(store, pool, "t", None, [])
    assert result.startswith("Error")
    base.add_document.assert_not_awaited()


async def test_add_documents_impl_rejects_over_cap():
    store, pool, base = _impl_deps()
    docs = ["d"] * (DOCUMENT_BATCH_MAX + 1)
    result = await add_documents_impl(store, pool, "t", None, docs)
    assert "too many" in result
    base.add_document.assert_not_awaited()


async def test_add_memories_batch_impl_queues_all_in_order():
    store, pool, base = _impl_deps()
    result = await add_memories_batch_impl(store, pool, "t", None, ["m1", "m2"])
    base.add_many.assert_awaited_once_with(
        ["m1", "m2"],
        namespace_id=None,
        session_id=None,
        source="add_memories_batch",
        provenance=None,
        api_key_id=None,
    )
    assert "Queued 2 memories" in result


async def test_add_memories_batch_impl_applies_provenance_to_batch():
    store, pool, base = _impl_deps()
    result = await add_memories_batch_impl(
        store,
        pool,
        "t",
        None,
        ["m1", "m2"],
        provenance={"source_type": "imported", "source_id": "backup.json"},
    )
    assert "Queued 2 memories" in result
    prov = base.add_many.await_args.kwargs["provenance"]
    assert prov.source_type == "imported"
    assert prov.source_id == "backup.json"


async def test_add_memories_batch_impl_rejects_invalid_provenance():
    store, pool, base = _impl_deps()
    result = await add_memories_batch_impl(
        store, pool, "t", None, ["m1"], provenance={"evidence_count": 0}
    )
    assert result.startswith("Error: invalid provenance")
    base.add_many.assert_not_awaited()


async def test_add_memories_batch_impl_rejects_empty():
    store, pool, base = _impl_deps()
    result = await add_memories_batch_impl(store, pool, "t", None, [])
    assert result.startswith("Error")
    base.add_many.assert_not_awaited()


async def test_add_memories_batch_impl_rejects_over_cap():
    store, pool, base = _impl_deps()
    contents = ["m"] * (MEMORY_BATCH_MAX + 1)
    result = await add_memories_batch_impl(store, pool, "t", None, contents)
    assert "too many" in result
    base.add_many.assert_not_awaited()


async def test_add_documents_impl_denies_without_namespace_write():
    store, pool, base = _impl_deps()
    store.get_namespace_access = AsyncMock(return_value=None)  # -> NOT_FOUND
    ns = str(uuid.uuid4())
    result = await add_documents_impl(store, pool, "t", None, ["d"], namespace_id=ns)
    assert result.startswith("Error")
    base.add_document.assert_not_awaited()


async def test_search_memory_impl_raises_on_namespace_denied():
    store, pool, base = _impl_deps()
    store.get_namespace_access = AsyncMock(return_value=None)  # -> NOT_FOUND
    ns = str(uuid.uuid4())
    with pytest.raises(ToolError):
        await search_memory_impl(store, pool, "t", 1, "q", namespace_id=ns)


async def test_create_namespace_impl_uses_the_store_and_returns_agents():
    from sqlalchemy.exc import IntegrityError

    store = AsyncMock()
    store.create_namespace = AsyncMock(
        return_value={
            "namespace_id": "ns-1",
            "name": "notes",
            "read_policy": "open",
            "write_policy": "grant",
        }
    )
    created = await create_namespace_impl(
        store, "tenant", 7, "notes", "open", "grant", admin=True
    )
    assert created["namespace_id"] == "ns-1"
    assert created["agents"] == []
    store.create_namespace.assert_awaited_once_with("tenant", "notes", "open", "grant")

    store.create_namespace = AsyncMock(side_effect=IntegrityError(None, None, None))
    with pytest.raises(ToolError, match="already exists"):
        await create_namespace_impl(store, "tenant", 7, "notes", admin=True)


async def test_create_namespace_impl_requires_an_admin_key_and_known_policies():
    store = AsyncMock()
    with pytest.raises(ToolError, match="admin"):
        await create_namespace_impl(store, "tenant", 7, "notes", admin=False)
    with pytest.raises(ToolError, match="open or grant"):
        await create_namespace_impl(
            store, "tenant", 7, "notes", "public", "grant", admin=True
        )
    store.create_namespace.assert_not_called()


async def test_list_namespaces_impl_returns_the_tenant_list():
    store = AsyncMock()
    store.list_namespaces = AsyncMock(
        return_value=[{"namespace_id": "ns-1", "name": "notes"}]
    )
    listed = await list_namespaces_impl(store, "tenant", 7)
    assert listed == {"namespaces": [{"namespace_id": "ns-1", "name": "notes"}]}
    store.list_namespaces.assert_awaited_once_with("tenant")


async def test_mcp_exposes_search_and_namespace_tools():
    import pesto_server.stdio as stdio
    from pesto_server.tools import create_mcp

    http_names = {tool.name for tool in await create_mcp().list_tools()}
    stdio._state = {
        "store": AsyncMock(),
        "pool": AsyncMock(),
        "tenant_id": "stdio-tenant",
    }
    stdio_names = {tool.name for tool in await stdio._build_mcp().list_tools()}
    for names in (http_names, stdio_names):
        assert {"search_memory", "create_namespace", "list_namespaces"} <= names


# ---------------------------------------------------------------------------
# stdio transport parity (same impls; this fixture is the local-trust state)
# ---------------------------------------------------------------------------


async def test_stdio_tools_route_through_shared_impls():
    """stdio registers the shared tools. This fixture has no bound agent, so an
    omitted agent_id acts as ``default`` and usage is logged without a key."""
    import pesto_server.stdio as stdio

    calls = []
    base = AsyncMock()
    base.add_document = AsyncMock()
    pool = AsyncMock()
    pool.get = lambda tid, aid="default": calls.append((tid, aid)) or base
    store = AsyncMock()
    store.log_usage = AsyncMock()
    stdio._state = {"store": store, "pool": pool, "tenant_id": "stdio-tenant"}

    mcp = stdio._build_mcp()
    names = {t.name for t in await mcp.list_tools()}
    assert {
        "add_memory",
        "search_memory",
        "create_namespace",
        "list_namespaces",
        "add_documents",
        "add_memories_batch",
    } <= names

    await mcp.call_tool("add_documents", {"documents": ["d1", "d2"]})
    assert base.add_document.await_count == 2
    assert ("stdio-tenant", "default") in calls


# ---------------------------------------------------------------------------
# REST endpoint tests
# ---------------------------------------------------------------------------


def _make_rest_store(*, tenant_id: str = "test-tenant") -> AsyncMock:
    """Store mock wired for REST auth (no rate limiting)."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=(tenant_id, 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    return store


async def test_memories_search_returns_id_and_text():
    """GET /memories/search returns [{"id": ..., "text": ..., "created_at": ...}]."""
    store = _make_rest_store()
    store.get_action_metadata = AsyncMock(
        return_value={42: (0.5, 0, None, None, None, None)}
    )
    app = create_app(store=store)

    mock_base = AsyncMock()
    mock_base.retrieve_with_ids = AsyncMock(
        return_value=[{"id": 42, "text": "I learned Python today"}]
    )

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        get_app_state().pool.get = lambda tid, aid="default": mock_base

        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get(
                "/memories/search",
                headers={"X-API-Key": "lk_test"},
                params={"query": "Python", "top_k": 3},
            )

    assert resp.status_code == 200
    assert resp.json() == [
        {"id": 42, "text": "I learned Python today", "created_at": None}
    ]
    mock_base.retrieve_with_ids.assert_awaited_once_with(
        "Python", top_k=3, namespace_id=None, session_id=None
    )


async def test_memories_search_requires_auth():
    """GET /memories/search without X-API-Key returns 401."""
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=None)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get("/memories/search", params={"query": "test"})

    assert resp.status_code == 401


async def test_delete_memory_returns_deleted_id():
    """DELETE /memories/{id} returns {"deleted": id} on success."""
    store = _make_rest_store()
    store.delete_memory = AsyncMock(return_value=True)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete("/memories/42", headers={"X-API-Key": "lk_test"})

    assert resp.status_code == 200
    assert resp.json() == {"deleted": 42}
    store.delete_memory.assert_awaited_once_with(
        "test-tenant",
        42,
        agent_id=None,
        reason=None,
        actor_agent="admin",
        actor_key_id=1,
    )


async def test_delete_memory_404_when_not_found():
    """DELETE /memories/{id} returns 404 when the memory does not exist."""
    store = _make_rest_store()
    store.delete_memory = AsyncMock(return_value=False)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete("/memories/99", headers={"X-API-Key": "lk_test"})

    assert resp.status_code == 404


async def test_delete_memory_cross_tenant_returns_404():
    """A key for tenant A cannot delete a memory belonging to tenant B.

    The store's delete_memory enforces tenant_id scoping at the SQL level and
    returns False when no row matches. The REST endpoint must surface that as 404.
    """
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("tenant-a", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    # Simulate tenant-B's memory not matching tenant-A's WHERE clause
    store.delete_memory = AsyncMock(return_value=False)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                "/memories/123", headers={"X-API-Key": "key-for-tenant-a"}
            )

    assert resp.status_code == 404
    # Confirm the store was called with tenant-A's ID, not tenant-B's
    store.delete_memory.assert_awaited_once_with(
        "tenant-a",
        123,
        agent_id=None,
        reason=None,
        actor_agent="admin",
        actor_key_id=1,
    )


async def test_clear_memories_returns_count():
    """DELETE /memories returns {"cleared": n}."""
    store = _make_rest_store()
    store.delete_all_memories = AsyncMock(return_value=7)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                "/memories",
                headers={"X-API-Key": "lk_test"},
                params={"agent_id": "bot"},
            )

    assert resp.status_code == 200
    assert resp.json() == {"cleared": 7}
    store.delete_all_memories.assert_awaited_once_with("test-tenant", agent_id="bot")


async def test_clear_memories_defaults_to_default_agent():
    """DELETE /memories without agent_id defaults to agent_id='default'."""
    store = _make_rest_store()
    store.delete_all_memories = AsyncMock(return_value=3)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                "/memories",
                headers={"X-API-Key": "lk_test"},
            )

    assert resp.status_code == 200
    assert resp.json() == {"cleared": 3}
    store.delete_all_memories.assert_awaited_once_with(
        "test-tenant", agent_id="default"
    )
