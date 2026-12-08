"""Every protected HTTP route must establish an authenticated binding."""

from unittest.mock import AsyncMock

import pytest
from asgi_lifespan import LifespanManager
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from starlette.routing import Mount

from pesto_server.app import create_app
from pesto_server.auth import _bound_agent_id_var, get_bound_agent_id
from pesto_server.routes.memories import authenticated_tenant


def test_unset_binding_fails_closed():
    with pytest.raises(RuntimeError, match="outside an authenticated context"):
        get_bound_agent_id()
    token = _bound_agent_id_var.set(None)
    try:
        assert get_bound_agent_id() is None
    finally:
        _bound_agent_id_var.reset(token)
    with pytest.raises(RuntimeError, match="outside an authenticated context"):
        get_bound_agent_id()


def _has_auth(dependant):
    return any(
        item.call is authenticated_tenant or _has_auth(item)
        for item in dependant.dependencies
    )


async def test_routes_require_authentication_or_explicit_public_mount(monkeypatch):
    monkeypatch.setenv("PESTO_PLAYGROUND", "1")
    monkeypatch.delenv("PESTO_API_DOCS", raising=False)
    store = AsyncMock()
    store.lookup_api_key.return_value = None
    app = create_app(store=store)
    middleware_paths = []
    for route in app.routes:
        if isinstance(route, Mount):
            assert route.path in {"/mcp", "/playground"}
        elif isinstance(route, APIRoute):
            if route.path in {"/health", "/"}:
                continue
            if route.path.startswith(("/namespaces", "/wiki/")):
                middleware_paths.append(route.path)
            else:
                assert _has_auth(route.dependant), (
                    f"{route.path} has no auth dependency"
                )
    assert middleware_paths
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/playground/")).status_code == 200
            assert (await client.get("/namespaces")).status_code == 401
            if any(path.startswith("/wiki/") for path in middleware_paths):
                assert (await client.post("/wiki/validate")).status_code == 401
            assert (await client.post("/mcp/")).status_code == 401
