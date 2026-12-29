"""Opt-in CORS via PESTO_CORS_ORIGINS (cross-instance playground)."""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

_ORIGIN = "http://localhost:8080"


def _make_store() -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.count_inflight_inbox = AsyncMock(return_value=0)
    return store


async def _request(store, method, path, headers):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await client.request(method, path, headers=headers)


async def test_cors_off_by_default(monkeypatch):
    monkeypatch.delenv("PESTO_CORS_ORIGINS", raising=False)
    resp = await _request(
        _make_store(),
        "GET",
        "/viz/pending",
        {"X-API-Key": "lk_test", "Origin": _ORIGIN},
    )
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers


async def test_cors_preflight_and_actual_request(monkeypatch):
    monkeypatch.setenv("PESTO_CORS_ORIGINS", _ORIGIN)

    # preflight is answered without auth
    resp = await _request(
        _make_store(),
        "OPTIONS",
        "/viz/pending",
        {
            "Origin": _ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-api-key",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == _ORIGIN
    assert "x-api-key" in resp.headers["access-control-allow-headers"].lower()

    for method in ("PATCH", "PUT"):
        resp = await _request(
            _make_store(),
            "OPTIONS",
            "/topics/lookup",
            {
                "Origin": _ORIGIN,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "x-api-key,content-type",
            },
        )
        assert resp.status_code == 200
        allowed = resp.headers["access-control-allow-methods"].upper()
        assert method in allowed

    # actual request carries the allow-origin header
    resp = await _request(
        _make_store(),
        "GET",
        "/viz/pending",
        {"X-API-Key": "lk_test", "Origin": _ORIGIN},
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == _ORIGIN


async def test_cors_unlisted_origin_gets_no_header(monkeypatch):
    monkeypatch.setenv("PESTO_CORS_ORIGINS", _ORIGIN)
    resp = await _request(
        _make_store(),
        "GET",
        "/viz/pending",
        {"X-API-Key": "lk_test", "Origin": "https://evil.example"},
    )
    assert "access-control-allow-origin" not in resp.headers
