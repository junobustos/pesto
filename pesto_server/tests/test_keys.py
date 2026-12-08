"""Self-service API keys: mint, cap, list, and tenant-scoped revoke."""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

_HEADERS = {"X-API-Key": "lk_test"}


def _make_store(existing_keys=None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.list_api_keys = AsyncMock(return_value=existing_keys or [])
    store.create_api_key = AsyncMock(return_value=7)
    store.revoke_tenant_api_key = AsyncMock(return_value=True)
    return store


async def _request(store, method, path, *, headers=None, json=None):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await client.request(
                method, path, headers=headers or _HEADERS, json=json
            )


async def test_mint_returns_plaintext_once_and_stores_hash_only():
    minted_meta = {
        "id": 7,
        "label": "laptop",
        "created_at": "2026-07-26T00:00:00",
        "revoked_at": None,
    }
    store = _make_store()
    store.list_api_keys = AsyncMock(side_effect=[[], [minted_meta]])

    resp = await _request(store, "POST", "/keys", json={"label": "laptop"})

    assert resp.status_code == 201
    body = resp.json()
    assert body["api_key"].startswith("lk_")
    assert body["key"] == minted_meta
    tenant, key_hash, label = store.create_api_key.await_args.args
    assert tenant == "test-tenant"
    assert label == "laptop"
    assert store.create_api_key.await_args.kwargs["agent_id"] is None
    assert len(key_hash) == 64 and key_hash != body["api_key"]  # sha256 hex


async def test_mint_cap_on_active_keys(monkeypatch):
    monkeypatch.setattr(
        "pesto_server.routes.keys.max_active_keys_per_tenant", lambda: 5
    )
    active = [
        {"id": i, "label": "", "created_at": None, "revoked_at": None} for i in range(5)
    ]
    store = _make_store(existing_keys=active)
    resp = await _request(store, "POST", "/keys", json={})
    assert resp.status_code == 409
    store.create_api_key.assert_not_awaited()


async def test_mint_above_legacy_cap_of_five():
    active = [
        {"id": i, "label": "", "created_at": None, "revoked_at": None} for i in range(6)
    ]
    store = _make_store(existing_keys=active)
    store.create_api_key.return_value = 99
    store.list_api_keys = AsyncMock(
        side_effect=[active, [{"id": 99, "label": "self-service", "agent_id": "a6"}]]
    )
    resp = await _request(store, "POST", "/keys", json={"agent_id": "a6"})
    assert resp.status_code == 201
    assert store.create_api_key.await_args.kwargs["agent_id"] == "a6"


async def test_mint_cap_ignores_revoked_keys():
    keys = [
        {"id": i, "label": "", "created_at": None, "revoked_at": "2026-07-01"}
        for i in range(5)
    ]
    store = _make_store()
    store.list_api_keys = AsyncMock(side_effect=[keys, keys])
    resp = await _request(store, "POST", "/keys", json={})
    assert resp.status_code == 201


async def test_list_keys_returns_metadata():
    keys = [{"id": 1, "label": "a", "created_at": None, "revoked_at": None}]
    store = _make_store(existing_keys=keys)
    resp = await _request(store, "GET", "/keys")
    assert resp.status_code == 200
    assert resp.json() == {"keys": keys}
    store.list_api_keys.assert_awaited_once_with("test-tenant")


async def test_revoke_is_tenant_scoped():
    store = _make_store()
    resp = await _request(store, "DELETE", "/keys/9")
    assert resp.status_code == 200
    store.revoke_tenant_api_key.assert_awaited_once_with("test-tenant", 9)

    store.revoke_tenant_api_key = AsyncMock(return_value=False)
    resp = await _request(store, "DELETE", "/keys/9")
    assert resp.status_code == 404


async def test_keys_require_auth():
    store = _make_store()
    store.lookup_api_key = AsyncMock(return_value=None)
    resp = await _request(store, "GET", "/keys")
    assert resp.status_code == 401


async def test_mint_returns_its_own_metadata_under_concurrency():
    store = _make_store()
    store.list_api_keys = AsyncMock(
        side_effect=[[], [{"id": 8, "agent_id": "other"}, {"id": 7, "agent_id": "own"}]]
    )
    resp = await _request(store, "POST", "/keys", json={"agent_id": "own"})
    assert resp.status_code == 201
    assert resp.json()["key"]["id"] == 7
