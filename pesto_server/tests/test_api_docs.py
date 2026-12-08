"""Interactive docs and the OpenAPI schema are opt-in via PESTO_API_DOCS.

The schema maps every route plus each request and
response shape. A public deployment must not serve it, so the default is off
and production never sets the env var.
"""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

DOC_PATHS = ("/openapi.json", "/docs", "/redoc")


def _make_store() -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.count_inflight_inbox = AsyncMock(return_value=0)
    return store


async def _get(path: str):
    app = create_app(store=_make_store())
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await client.get(path)


async def test_docs_are_off_by_default(monkeypatch):
    monkeypatch.delenv("PESTO_API_DOCS", raising=False)
    for path in DOC_PATHS:
        resp = await _get(path)
        assert resp.status_code == 404, f"{path} must not be served by default"


async def test_openapi_does_not_leak_routes_by_default(monkeypatch):
    """The schema is the reconnaissance surface — assert it is truly gone,
    not merely unlinked."""
    monkeypatch.delenv("PESTO_API_DOCS", raising=False)
    resp = await _get("/openapi.json")
    assert resp.status_code == 404
    assert "/memories" not in resp.text


async def test_docs_can_be_enabled_for_local_dev(monkeypatch):
    monkeypatch.setenv("PESTO_API_DOCS", "1")
    resp = await _get("/openapi.json")
    assert resp.status_code == 200
    assert "/memories" in resp.text
    assert "/provision" not in resp.json()["paths"]
    assert "/viz/config" not in resp.json()["paths"]
