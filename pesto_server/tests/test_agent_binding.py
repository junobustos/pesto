"""API keys bound to one agent cannot act as another.

Tenant-admin keys (no bound agent, including the legacy 3-tuple lookup)
keep the previous behavior and may name any agent_id.
"""

from unittest.mock import AsyncMock

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_core.long_term.topics import TopicError
from pesto_server.app import create_app, get_app_state
from pesto_server.auth import AgentBindingError, resolve_agent_id
from pesto_server.limits import (
    DEFAULT_MAX_ACTIVE_KEYS_PER_TENANT,
    DEFAULT_MAX_AGENTS_PER_NAMESPACE,
    max_active_keys_per_tenant,
    max_agents_per_namespace,
)
from pesto_server.tool_impls import _require_actions_writable

_HEADERS = {"X-API-Key": "lk_test"}
_MCP_HEADERS = {
    "X-API-Key": "lk_test",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _store(agent_id, *, legacy_tuple: bool = False) -> AsyncMock:
    store = AsyncMock()
    if legacy_tuple:
        result = ("test-tenant", 1, None)
    else:
        result = ("test-tenant", 1, None, agent_id)
    store.lookup_api_key = AsyncMock(return_value=result)
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.list_api_keys = AsyncMock(return_value=[])
    store.create_api_key = AsyncMock()
    return store


def _mcp(tool: str, arguments: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }


class _Session:
    def __init__(self, store):
        self.store = store
        self.calls: list[tuple[str, str]] = []
        self.base = AsyncMock()
        self.base.add = AsyncMock()
        self.base.retrieve_with_ids = AsyncMock(return_value=[])

    async def __aenter__(self):
        self._app = create_app(store=self.store)
        self._lm = LifespanManager(self._app)
        manager = await self._lm.__aenter__()

        def _get(tenant_id, agent_id="default"):
            self.calls.append((tenant_id, agent_id))
            return self.base

        get_app_state().pool.get = _get
        self.client = AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        )
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self.client.__aexit__(*exc)
        await self._lm.__aexit__(*exc)


def test_resolve_admin_key_defaults_and_accepts_any_agent():
    assert resolve_agent_id(None, None) == "default"
    assert resolve_agent_id("scout", None) == "scout"
    assert resolve_agent_id("  ", None) == "default"


def test_resolve_bound_key_rejects_a_different_agent():
    assert resolve_agent_id(None, "rover") == "rover"
    assert resolve_agent_id("rover", "rover") == "rover"
    with pytest.raises(AgentBindingError, match="rover") as exc:
        resolve_agent_id("scout", "rover")
    assert "scout" in str(exc.value)


def test_default_caps_cover_a_shared_namespace():
    assert DEFAULT_MAX_AGENTS_PER_NAMESPACE >= 20
    assert DEFAULT_MAX_ACTIVE_KEYS_PER_TENANT >= 20
    assert max_agents_per_namespace() == DEFAULT_MAX_AGENTS_PER_NAMESPACE
    assert max_active_keys_per_tenant() == DEFAULT_MAX_ACTIVE_KEYS_PER_TENANT


def test_caps_read_env_and_reject_an_unbounded_override(monkeypatch):
    monkeypatch.setenv("PESTO_MAX_AGENTS_PER_NAMESPACE", "20")
    monkeypatch.setenv("PESTO_MAX_ACTIVE_KEYS_PER_TENANT", "40")
    assert max_agents_per_namespace() == 20
    assert max_active_keys_per_tenant() == 40
    monkeypatch.setenv("PESTO_MAX_AGENTS_PER_NAMESPACE", "999999")
    with pytest.raises(Exception) as exc:
        max_agents_per_namespace()
    assert exc.value.status_code == 500


async def test_bound_key_cannot_write_or_read_as_another_agent():
    async with _Session(_store("agent-a")) as session:
        write = await session.client.post(
            "/memories",
            headers=_HEADERS,
            json={"content": "spoofed", "agent_id": "agent-b"},
        )
        read = await session.client.get(
            "/memories/search",
            headers=_HEADERS,
            params={"query": "spoofed", "agent_id": "agent-b"},
        )
        listed = await session.client.get(
            "/memories",
            headers=_HEADERS,
            params={"agent_id": "agent-b"},
        )
        graph = await session.client.get(
            "/viz/graph", headers=_HEADERS, params={"agent_id": "agent-b"}
        )
    assert write.status_code == 403
    assert read.status_code == 403
    assert listed.status_code == 403
    assert graph.status_code == 403
    assert "agent-a" in write.json()["detail"]
    assert "agent-b" in write.json()["detail"]
    session.base.add.assert_not_awaited()
    session.base.retrieve_with_ids.assert_not_awaited()
    assert session.calls == []


async def test_bound_key_writes_and_reads_as_itself_and_when_agent_is_omitted():
    async with _Session(_store("agent-a")) as session:
        explicit = await session.client.post(
            "/memories",
            headers=_HEADERS,
            json={"content": "mine", "agent_id": "agent-a"},
        )
        omitted = await session.client.post(
            "/memories", headers=_HEADERS, json={"content": "also mine"}
        )
        tenant = await session.client.get("/tenant", headers=_HEADERS)
    assert explicit.status_code == 202
    assert omitted.status_code == 202
    assert session.calls == [("test-tenant", "agent-a"), ("test-tenant", "agent-a")]
    assert tenant.json() == {
        "tenant_id": "test-tenant",
        "agent_id": "agent-a",
        "key_scope": "agent",
    }


async def test_legacy_and_admin_keys_may_act_as_any_agent():
    for store in (_store(None), _store(None, legacy_tuple=True)):
        async with _Session(store) as session:
            resp = await session.client.post(
                "/memories",
                headers=_HEADERS,
                json={"content": "shared", "agent_id": "agent-b"},
            )
            tenant = await session.client.get("/tenant", headers=_HEADERS)
        assert resp.status_code == 202
        assert session.calls == [("test-tenant", "agent-b")]
        assert tenant.json()["agent_id"] is None
        assert tenant.json()["key_scope"] == "tenant"


async def test_mcp_bound_key_cannot_write_or_read_as_another_agent():
    async with _Session(_store("agent-a")) as session:
        write = await session.client.post(
            "/mcp/",
            headers=_MCP_HEADERS,
            json=_mcp("add_memory", {"content": "x", "agent_id": "agent-b"}),
        )
        read = await session.client.post(
            "/mcp/",
            headers=_MCP_HEADERS,
            json=_mcp("search_memory", {"query": "x", "agent_id": "agent-b"}),
        )
        dream = await session.client.post(
            "/mcp/",
            headers=_MCP_HEADERS,
            json=_mcp("dream", {"agent_id": "agent-b"}),
        )
    assert write.status_code == 403
    assert read.status_code == 403
    assert dream.status_code == 403
    assert "cannot act as agent 'agent-b'" in write.json()["detail"]
    session.base.add.assert_not_awaited()
    session.base.retrieve_with_ids.assert_not_awaited()
    assert session.calls == []


async def test_mcp_bound_key_uses_its_agent_when_the_argument_is_omitted():
    async with _Session(_store("agent-a")) as session:
        matched = await session.client.post(
            "/mcp/",
            headers=_MCP_HEADERS,
            json=_mcp("add_memory", {"content": "x", "agent_id": "agent-a"}),
        )
        omitted = await session.client.post(
            "/mcp/",
            headers=_MCP_HEADERS,
            json=_mcp("search_memory", {"query": "x"}),
        )
    assert matched.status_code == 200
    assert omitted.status_code == 200
    assert ("test-tenant", "agent-a") in session.calls
    assert all(agent == "agent-a" for _, agent in session.calls)
    session.base.add.assert_awaited()
    session.base.retrieve_with_ids.assert_awaited()


async def test_mcp_admin_key_may_name_another_agent():
    async with _Session(_store(None)) as session:
        resp = await session.client.post(
            "/mcp/",
            headers=_MCP_HEADERS,
            json=_mcp("add_memory", {"content": "x", "agent_id": "agent-b"}),
        )
    assert resp.status_code == 200
    assert ("test-tenant", "agent-b") in session.calls


async def test_bound_key_cannot_mint_for_another_agent_or_an_admin_key():
    async with _Session(_store("agent-a")) as session:
        other = await session.client.post(
            "/keys", headers=_HEADERS, json={"agent_id": "agent-b"}
        )
        admin = await session.client.post(
            "/keys", headers=_HEADERS, json={"tenant_admin": True}
        )
        same = await session.client.post(
            "/keys", headers=_HEADERS, json={"label": "rotation"}
        )
    assert other.status_code == 403
    assert admin.status_code == 403
    assert same.status_code == 201
    assert session.store.create_api_key.await_args.kwargs["agent_id"] == "agent-a"


async def test_admin_key_mints_a_bound_key_or_another_admin_key():
    async with _Session(_store(None)) as session:
        session.store.create_api_key.side_effect = [2, 3]
        session.store.list_api_keys = AsyncMock(
            side_effect=[
                [],
                [
                    {
                        "id": 2,
                        "label": "rover",
                        "agent_id": "rover",
                        "revoked_at": None,
                    }
                ],
                [
                    {
                        "id": 2,
                        "label": "rover",
                        "agent_id": "rover",
                        "revoked_at": None,
                    }
                ],
                [
                    {
                        "id": 3,
                        "label": "admin",
                        "agent_id": None,
                        "revoked_at": None,
                    }
                ],
            ]
        )
        bound = await session.client.post(
            "/keys",
            headers=_HEADERS,
            json={"label": "rover", "agent_id": "rover"},
        )
        admin = await session.client.post(
            "/keys", headers=_HEADERS, json={"tenant_admin": True, "label": "admin"}
        )
    assert bound.status_code == 201
    assert bound.json()["key"]["agent_id"] == "rover"
    assert admin.status_code == 201
    assert session.store.create_api_key.await_args_list[0].kwargs["agent_id"] == "rover"
    assert session.store.create_api_key.await_args_list[1].kwargs["agent_id"] is None


def _not_found(memory_id: int) -> dict:
    return {"detail": f"Memory {memory_id} not found"}


async def test_bound_key_delete_and_trace_use_its_agent_and_404():
    """A bound key's by-id delete and trace are filtered to that agent.

    The store is what hides another agent's row. The HTTP body for a miss
    is the same shape either way: status 404 and ``Memory {id} not found``.
    """
    store = _store("agent-a")
    store.delete_memory = AsyncMock(return_value=False)
    store.get_memory_trace = AsyncMock(return_value=None)
    async with _Session(store) as session:
        deleted = await session.client.delete("/memories/42", headers=_HEADERS)
        traced = await session.client.get("/memories/42/trace", headers=_HEADERS)
        missing = await session.client.get("/memories/99/trace", headers=_HEADERS)
    assert deleted.status_code == 404
    assert deleted.json() == _not_found(42)
    assert traced.status_code == 404
    assert traced.json() == _not_found(42)
    assert missing.status_code == 404
    assert missing.json() == _not_found(99)
    assert set(traced.json()) == set(missing.json())
    store.delete_memory.assert_awaited_once_with(
        "test-tenant",
        42,
        agent_id="agent-a",
        reason=None,
        actor_agent="agent-a",
        actor_key_id=1,
    )
    assert store.get_memory_trace.await_args_list[0].args == ("test-tenant", 42)
    assert store.get_memory_trace.await_args_list[0].kwargs == {"agent_id": "agent-a"}
    assert store.get_memory_trace.await_args_list[1].kwargs == {"agent_id": "agent-a"}


async def test_admin_and_legacy_keys_delete_and_trace_any_memory_in_the_tenant():
    for store in (_store(None), _store(None, legacy_tuple=True)):
        store.delete_memory = AsyncMock(return_value=True)
        store.get_memory_trace = AsyncMock(return_value={"id": 42, "text": "beta"})
        async with _Session(store) as session:
            deleted = await session.client.delete("/memories/42", headers=_HEADERS)
            traced = await session.client.get("/memories/42/trace", headers=_HEADERS)
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": 42}
        assert traced.status_code == 200
        assert traced.json()["text"] == "beta"
        store.delete_memory.assert_awaited_once_with(
            "test-tenant",
            42,
            agent_id=None,
            reason=None,
            actor_agent="admin",
            actor_key_id=1,
        )
        store.get_memory_trace.assert_awaited_once_with(
            "test-tenant", 42, agent_id=None
        )


async def test_unwritable_memory_id_matches_a_missing_id():
    """Pin and relation must not answer 403 for another agent's private id."""
    store = AsyncMock()
    store.describe_actions = AsyncMock(
        return_value=[{"id": 5, "agent_id": "agent-b", "namespace_id": None}]
    )
    with pytest.raises(TopicError) as hidden:
        await _require_actions_writable(store, "tenant", "agent-a", [5])
    store.describe_actions = AsyncMock(return_value=[])
    with pytest.raises(TopicError) as missing:
        await _require_actions_writable(store, "tenant", "agent-a", [5])
    assert hidden.value.status_code == missing.value.status_code == 404
    assert hidden.value.detail == missing.value.detail == "memory not found"
