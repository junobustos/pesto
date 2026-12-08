"""REST dream uses the shared implementation and enforces identity."""

from unittest.mock import AsyncMock, patch

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app


async def test_dream_triggers_are_admin_only_and_globally_serialized():
    import asyncio
    from types import SimpleNamespace

    from pesto_server.app import get_app_state

    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, None)
    store.count_recent_requests.return_value = 0
    store.start_dream_run.return_value = True
    store.get_namespace_access.return_value = {
        "read_policy": "open",
        "write_policy": "open",
        "can_read": True,
        "can_write": True,
    }
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_dream(*args, **kwargs):
        started.set()
        await finish.wait()
        return {"gists_created": 0}

    app = create_app(store=store)
    with patch("pesto_server.routes.dream.dream_impl", side_effect=slow_dream):
        async with LifespanManager(app) as manager:
            async with AsyncClient(
                transport=ASGITransport(app=manager.app), base_url="http://test"
            ) as client:
                headers = {"X-API-Key": "lk_test"}
                base = SimpleNamespace(_llm_client=None)
                get_app_state().pool.get = lambda *_args: base
                assert (await client.post("/dream", json={})).status_code == 401
                assert (
                    await client.post("/dream", headers=headers, json={})
                ).status_code == 503
                base._llm_client = object()
                result = await client.post(
                    "/dream", headers=headers, json={"agent_id": "alice"}
                )
                assert result.status_code == 202
                run_id = result.json()["run_id"]
                await started.wait()
                same = await client.post(
                    "/dream", headers=headers, json={"agent_id": "alice"}
                )
                other = await client.post(
                    "/dream", headers=headers, json={"agent_id": "bob"}
                )
                assert same.status_code == other.status_code == 409
                assert same.json()["detail"]["run_id"] == run_id
                assert other.json()["detail"]["run_id"] == run_id
                store.lookup_api_key.return_value = ("tenant", 1, None, "alice")
                assert (
                    await client.post("/dream", headers=headers, json={})
                ).status_code == 403
                finish.set()
                await asyncio.gather(*tuple(get_app_state().dream_tasks))


async def test_status_admin_only_and_redacts_model(monkeypatch):
    monkeypatch.setenv("PESTO_LLM_PROVIDER", "local")
    monkeypatch.setenv("PESTO_LLM_MODEL", "https://user:password@example.test/model")
    monkeypatch.delenv("PESTO_LLM_BASE_URL", raising=False)
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, None)
    store.count_recent_requests.return_value = 0
    store.get_service_status.return_value = {
        "db": True,
        "migration_revision": "004",
        "inbox_pending": 0,
    }
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            assert (await client.get("/status")).status_code == 401
            result = await client.get("/status", headers={"X-API-Key": "lk_test"})
            assert result.status_code == 200
            assert result.json()["llm"]["model"] is None
            assert "password" not in result.text
            store.lookup_api_key.return_value = ("tenant", 1, None, "alice")
            assert (
                await client.get("/status", headers={"X-API-Key": "lk_test"})
            ).status_code == 403


async def test_status_health_probe_and_database_failure(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("PESTO_LLM_PROVIDER", "local")
    monkeypatch.setenv("PESTO_LLM_MODEL", "local-model")
    monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://user:secret@localhost:9999/v1")
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, None)
    store.count_recent_requests.return_value = 0
    store.get_service_status.side_effect = RuntimeError("database password")

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url):
            assert url.endswith("/v1/models")
            return SimpleNamespace(is_success=False)

    app = create_app(store=store)
    with patch("pesto_server.routes.status.httpx.AsyncClient", return_value=Client()):
        async with LifespanManager(app) as manager:
            async with AsyncClient(
                transport=ASGITransport(app=manager.app), base_url="http://test"
            ) as client:
                response = await client.get("/status", headers={"X-API-Key": "lk_test"})
    assert response.status_code == 200
    assert response.json()["db"] is False
    assert response.json()["ok"] is False
    assert response.json()["llm"] == {
        "provider": "local",
        "model": "local-model",
        "reachable": False,
    }
    assert "secret" not in response.text and "password" not in response.text


async def test_hosted_provider_status_has_no_network_probe(monkeypatch):
    monkeypatch.setenv("PESTO_LLM_PROVIDER", "gemini")
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, None)
    store.count_recent_requests.return_value = 0
    store.get_service_status.return_value = {
        "db": True,
        "migration_revision": "004",
        "inbox_pending": 0,
    }
    app = create_app(store=store)
    with patch("pesto_server.routes.status.httpx.AsyncClient") as client_factory:
        async with LifespanManager(app) as manager:
            async with AsyncClient(
                transport=ASGITransport(app=manager.app), base_url="http://test"
            ) as client:
                response = await client.get("/status", headers={"X-API-Key": "lk_test"})
    assert response.status_code == 200
    assert response.json()["llm"] == {
        "provider": "gemini",
        "model": "gemini-3-flash-preview",
        "reachable": None,
    }
    client_factory.assert_not_called()
