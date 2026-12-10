"""POST /memories/batch: 202 semantics, batch cap, namespace ACL."""

import uuid
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

_NS_ID = str(uuid.uuid4())
_HEADERS = {"X-API-Key": "lk_test"}


def _make_store(access: dict | None = None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=access)
    return store


async def _post_batch(store, payload, *, base=None):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        if base is not None:
            from pesto_server.app import get_app_state

            get_app_state().pool.get = lambda tid, aid="default": base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await client.post("/memories/batch", headers=_HEADERS, json=payload)


async def test_batch_returns_202_with_queued_count():
    store = _make_store()
    base = AsyncMock()
    base.add_many = AsyncMock(return_value=3)

    resp = await _post_batch(store, {"contents": ["a", "b", "c"]}, base=base)

    assert resp.status_code == 202
    assert resp.json() == {"queued": 3}
    base.add_many.assert_awaited_once_with(
        ["a", "b", "c"],
        namespace_id=None,
        session_id=None,
        source="rest",
        api_key_id=1,
    )


async def test_batch_namespace_acl_checked_once_before_enqueue():
    store = _make_store(
        access={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": True,
            "can_read": True,
            "can_write": True,
        }
    )
    base = AsyncMock()
    base.add_many = AsyncMock(return_value=2)

    resp = await _post_batch(
        store,
        {"contents": ["a", "b"], "agent_id": "writer", "namespace_id": _NS_ID},
        base=base,
    )

    assert resp.status_code == 202
    store.get_namespace_access.assert_awaited_once()
    base.add_many.assert_awaited_once_with(
        ["a", "b"],
        namespace_id=_NS_ID,
        session_id=None,
        source="rest",
        api_key_id=1,
    )


async def test_batch_without_write_access_returns_403_and_queues_nothing():
    store = _make_store(
        access={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": True,
            "can_read": True,
            "can_write": False,
        }
    )
    base = AsyncMock()

    resp = await _post_batch(
        store,
        {"contents": ["a"], "agent_id": "reader", "namespace_id": _NS_ID},
        base=base,
    )

    assert resp.status_code == 403
    base.add_many.assert_not_awaited()


async def test_batch_over_cap_returns_422():
    store = _make_store()
    resp = await _post_batch(store, {"contents": [f"m{i}" for i in range(101)]})
    assert resp.status_code == 422


async def test_batch_empty_list_returns_422():
    store = _make_store()
    resp = await _post_batch(store, {"contents": []})
    assert resp.status_code == 422
