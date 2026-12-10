"""Tests for namespace REST endpoints."""

import uuid
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError

from pesto_server.app import create_app

_NS_ID = str(uuid.uuid4())
_HEADERS = {"X-API-Key": "lk_test"}


def _make_store(tenant_id: str = "test-tenant") -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=(tenant_id, 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    return store


def _ns_payload(**overrides):
    return {
        "namespace_id": _NS_ID,
        "name": "ns",
        "read_policy": "grant",
        "write_policy": "grant",
        "created_at": "2026-01-01T00:00:00+00:00",
        **overrides,
    }


# ---------------------------------------------------------------------------
# POST /namespaces
# ---------------------------------------------------------------------------


async def test_create_namespace_returns_201():
    store = _make_store()
    store.create_namespace = AsyncMock(
        return_value=_ns_payload(name="research-workflow")
    )
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces",
                headers=_HEADERS,
                json={
                    "name": "research-workflow",
                    "read_policy": "grant",
                    "write_policy": "grant",
                },
            )

    assert resp.status_code == 201
    body = resp.json()
    assert body["namespace_id"] == _NS_ID
    assert body["name"] == "research-workflow"
    assert body["read_policy"] == "grant"
    assert body["write_policy"] == "grant"
    assert "created_at" in body


async def test_create_namespace_defaults_policies():
    """Omitting read_policy / write_policy should default to 'grant'."""
    store = _make_store()
    store.create_namespace = AsyncMock(return_value=_ns_payload())
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces", headers=_HEADERS, json={"name": "ns"}
            )

    assert resp.status_code == 201
    store.create_namespace.assert_awaited_once()
    args = store.create_namespace.call_args[0]
    assert args[2] == "grant"  # read_policy
    assert args[3] == "grant"  # write_policy


async def test_create_namespace_scoped_to_authenticated_tenant():
    store = _make_store("my-tenant")
    store.create_namespace = AsyncMock(return_value=_ns_payload())
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            await client.post("/namespaces", headers=_HEADERS, json={"name": "ns"})

    args = store.create_namespace.call_args[0]
    assert args[0] == "my-tenant"


async def test_create_namespace_requires_auth():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post("/namespaces", json={"name": "ns"})

    assert resp.status_code == 401


async def test_create_namespace_missing_name_returns_422():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post("/namespaces", headers=_HEADERS, json={})

    assert resp.status_code == 422


async def test_create_namespace_duplicate_name_returns_409():
    store = _make_store()
    store.create_namespace = AsyncMock(side_effect=IntegrityError(None, None, None))
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces", headers=_HEADERS, json={"name": "existing"}
            )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "Namespace name already exists"


async def test_grant_agent_invalid_uuid_returns_422():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces/not-a-uuid/agents",
                headers=_HEADERS,
                json={"agent_id": "a", "can_read": True, "can_write": False},
            )

    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /namespaces/{namespace_id}/agents
# ---------------------------------------------------------------------------


async def test_grant_agent_returns_200():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID, "name": "ns"})
    store.grant_agent = AsyncMock(
        return_value={
            "namespace_id": _NS_ID,
            "agent_id": "summariser",
            "can_read": True,
            "can_write": False,
        }
    )
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/namespaces/{_NS_ID}/agents",
                headers=_HEADERS,
                json={"agent_id": "summariser", "can_read": True, "can_write": False},
            )

    assert resp.status_code == 200
    body = resp.json()
    assert body["namespace_id"] == _NS_ID
    assert body["agent_id"] == "summariser"
    assert body["can_read"] is True
    assert body["can_write"] is False


async def test_grant_agent_calls_store_with_correct_args():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.grant_agent = AsyncMock(
        return_value={
            "namespace_id": _NS_ID,
            "agent_id": "writer",
            "can_read": True,
            "can_write": True,
        }
    )
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            await client.post(
                f"/namespaces/{_NS_ID}/agents",
                headers=_HEADERS,
                json={"agent_id": "writer", "can_read": True, "can_write": True},
            )

    store.grant_agent.assert_awaited_once_with(_NS_ID, "writer", True, True)


async def test_grant_agent_namespace_not_found_returns_404():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value=None)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/namespaces/{_NS_ID}/agents",
                headers=_HEADERS,
                json={"agent_id": "a", "can_read": True, "can_write": False},
            )

    assert resp.status_code == 404


async def test_grant_agent_requires_auth():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/namespaces/{_NS_ID}/agents",
                json={"agent_id": "a", "can_read": True, "can_write": False},
            )

    assert resp.status_code == 401


async def _grant(store, agent_id: str):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await client.post(
                f"/namespaces/{_NS_ID}/agents",
                headers=_HEADERS,
                json={"agent_id": agent_id, "can_read": True, "can_write": False},
            )


def _agents(n: int) -> list[dict]:
    return [
        {"agent_id": f"agent-{i}", "can_read": True, "can_write": True}
        for i in range(n)
    ]


async def test_grant_agent_allows_more_than_five():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.list_namespace_agents = AsyncMock(return_value=_agents(12))
    store.grant_agent = AsyncMock(
        return_value={
            "namespace_id": _NS_ID,
            "agent_id": "thirteenth",
            "can_read": True,
            "can_write": False,
        }
    )
    resp = await _grant(store, "thirteenth")
    assert resp.status_code == 200
    store.grant_agent.assert_awaited_once()


async def test_grant_agent_at_default_cap_returns_422():
    from pesto_server.limits import DEFAULT_MAX_AGENTS_PER_NAMESPACE

    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.list_namespace_agents = AsyncMock(
        return_value=_agents(DEFAULT_MAX_AGENTS_PER_NAMESPACE)
    )
    resp = await _grant(store, "one-more")
    assert resp.status_code == 422
    assert f"at most {DEFAULT_MAX_AGENTS_PER_NAMESPACE}" in resp.json()["detail"]
    store.grant_agent.assert_not_awaited()


async def test_grant_agent_respects_configured_cap(monkeypatch):
    monkeypatch.setenv("PESTO_MAX_AGENTS_PER_NAMESPACE", "5")
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.list_namespace_agents = AsyncMock(return_value=_agents(5))
    resp = await _grant(store, "sixth")
    assert resp.status_code == 422
    assert "at most 5" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# POST /namespaces with atomic agents list
# ---------------------------------------------------------------------------


async def test_create_namespace_with_agents_uses_atomic_store_method():
    store = _make_store()
    store.create_namespace_with_agents = AsyncMock(
        return_value={
            **_ns_payload(name="team"),
            "agents": [
                {"agent_id": "a", "can_read": True, "can_write": True},
                {"agent_id": "b", "can_read": True, "can_write": True},
            ],
        }
    )
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces",
                headers=_HEADERS,
                json={"name": "team", "agents": ["a", "b"]},
            )

    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "team"
    assert [a["agent_id"] for a in body["agents"]] == ["a", "b"]
    # Single store call — no separate grant_agent loop that could leave partial state.
    store.create_namespace_with_agents.assert_awaited_once_with(
        "test-tenant", "team", "grant", "grant", ["a", "b"]
    )
    store.create_namespace.assert_not_awaited()
    store.grant_agent.assert_not_awaited()


async def test_create_namespace_without_agents_uses_plain_create():
    store = _make_store()
    store.create_namespace = AsyncMock(return_value=_ns_payload())
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces", headers=_HEADERS, json={"name": "ns"}
            )

    assert resp.status_code == 201
    body = resp.json()
    assert body["agents"] == []
    store.create_namespace.assert_awaited_once()
    store.create_namespace_with_agents.assert_not_awaited()


async def test_create_namespace_too_many_agents_returns_422():
    from pesto_server.limits import DEFAULT_MAX_AGENTS_PER_NAMESPACE

    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/namespaces",
                headers=_HEADERS,
                json={
                    "name": "team",
                    "agents": [
                        f"a{i}" for i in range(DEFAULT_MAX_AGENTS_PER_NAMESPACE + 1)
                    ],
                },
            )

    assert resp.status_code == 422
    assert f"at most {DEFAULT_MAX_AGENTS_PER_NAMESPACE}" in resp.json()["detail"]
    store.create_namespace_with_agents.assert_not_awaited()


# ---------------------------------------------------------------------------
# GET /namespaces/{id}/agents
# ---------------------------------------------------------------------------


async def test_list_namespace_agents_returns_200():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.list_namespace_agents = AsyncMock(
        return_value=[
            {"agent_id": "a", "can_read": True, "can_write": True},
            {"agent_id": "b", "can_read": True, "can_write": False},
        ]
    )
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get(f"/namespaces/{_NS_ID}/agents", headers=_HEADERS)

    assert resp.status_code == 200
    assert len(resp.json()["agents"]) == 2
    store.list_namespace_agents.assert_awaited_once_with("test-tenant", _NS_ID)


async def test_list_namespace_agents_not_found_returns_404():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value=None)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get(f"/namespaces/{_NS_ID}/agents", headers=_HEADERS)

    assert resp.status_code == 404


async def test_list_namespace_agents_invalid_uuid_returns_422():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.get("/namespaces/bogus/agents", headers=_HEADERS)

    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# DELETE /namespaces/{id}/agents/{agent_id}
# ---------------------------------------------------------------------------


async def test_remove_namespace_agent_returns_200():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.remove_namespace_agent = AsyncMock(return_value=True)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/namespaces/{_NS_ID}/agents/a", headers=_HEADERS
            )

    assert resp.status_code == 200
    assert resp.json() == {"removed": "a"}
    store.remove_namespace_agent.assert_awaited_once_with("test-tenant", _NS_ID, "a")


async def test_remove_namespace_agent_not_in_namespace_returns_404():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value={"namespace_id": _NS_ID})
    store.remove_namespace_agent = AsyncMock(return_value=False)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/namespaces/{_NS_ID}/agents/ghost", headers=_HEADERS
            )

    assert resp.status_code == 404


async def test_remove_namespace_agent_namespace_not_found_returns_404():
    store = _make_store()
    store.get_namespace = AsyncMock(return_value=None)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/namespaces/{_NS_ID}/agents/a", headers=_HEADERS
            )

    assert resp.status_code == 404


async def test_remove_namespace_agent_requires_auth():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(f"/namespaces/{_NS_ID}/agents/a")

    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /memories with namespace_id (403 enforcement)
# ---------------------------------------------------------------------------


async def test_add_memory_with_namespace_non_member_returns_403():
    store = _make_store()
    store.get_namespace_access = AsyncMock(
        return_value={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": False,
            "can_read": False,
            "can_write": False,
        }
    )
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/memories",
                headers=_HEADERS,
                json={
                    "content": "hello",
                    "agent_id": "outsider",
                    "namespace_id": _NS_ID,
                },
            )

    assert resp.status_code == 403
    assert "write access" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# DELETE /namespaces/{id}
# ---------------------------------------------------------------------------


async def test_delete_namespace_returns_200():
    store = _make_store()
    store.delete_namespace = AsyncMock(return_value=True)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(f"/namespaces/{_NS_ID}", headers=_HEADERS)

    assert resp.status_code == 200
    assert resp.json() == {"deleted": _NS_ID}
    store.delete_namespace.assert_awaited_once_with("test-tenant", _NS_ID)


async def test_delete_namespace_not_found_returns_404():
    store = _make_store()
    store.delete_namespace = AsyncMock(return_value=False)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(f"/namespaces/{_NS_ID}", headers=_HEADERS)

    assert resp.status_code == 404


async def test_delete_namespace_invalid_uuid_returns_422():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete("/namespaces/not-a-uuid", headers=_HEADERS)

    assert resp.status_code == 422


async def test_delete_namespace_requires_auth():
    store = _make_store()
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.delete(f"/namespaces/{_NS_ID}")

    assert resp.status_code == 401


async def test_add_memory_with_namespace_member_succeeds():
    store = _make_store()
    store.get_namespace_access = AsyncMock(
        return_value={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": True,
            "can_read": True,
            "can_write": True,
        }
    )

    mock_base = AsyncMock()
    mock_base.add = AsyncMock()

    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        from pesto_server.app import get_app_state

        state = get_app_state()
        state.pool.get = lambda tid, aid="default": mock_base

        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/memories",
                headers=_HEADERS,
                json={
                    "content": "hello",
                    "agent_id": "insider",
                    "namespace_id": _NS_ID,
                },
            )

    assert resp.status_code == 202
    mock_base.add.assert_awaited_once_with(
        "hello",
        namespace_id=_NS_ID,
        session_id=None,
        source="rest",
        api_key_id=1,
    )
