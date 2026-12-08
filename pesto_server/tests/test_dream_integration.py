"""Dream report access boundaries against a disposable Postgres database."""

import asyncio
import hashlib
import os
import secrets
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_core.long_term.postgres_store import PostgresMemoryStore
from pesto_server.app import create_app, get_app_state

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


async def test_dream_report_and_trigger_authorization():
    if not DATABASE_URL:
        pytest.skip("Disposable DATABASE_URL not set")
    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    tenant = "test_dream_" + uuid.uuid4().hex[:8]
    other_tenant = "test_dream_" + uuid.uuid4().hex[:8]

    async def key(tid, agent):
        raw = "lk_" + secrets.token_urlsafe(32)
        await store.create_api_key(
            tid, hashlib.sha256(raw.encode()).hexdigest(), "test", agent_id=agent
        )
        return {"X-API-Key": raw}

    try:
        admin = await key(tenant, None)
        alice = await key(tenant, "alice")
        bob = await key(tenant, "bob")
        other = await key(other_tenant, None)
        own_run = str(uuid.uuid4())
        await store.start_dream_run(tenant, own_run, agent_id="alice")
        await store.finish_dream_run(
            tenant, own_run, status="completed", report={"gists_created": 1}
        )
        ns = await store.create_namespace(tenant, "private", "grant", "grant")
        ns_id = ns["namespace_id"]
        await store.grant_agent(ns_id, "alice", True, True)
        ns_run = str(uuid.uuid4())
        await store.start_dream_run(tenant, ns_run, namespace_id=ns_id)
        await store.finish_dream_run(
            tenant, ns_run, status="completed", report={"gists_created": 2}
        )
        app = create_app(store=store)

        async def fake_dream(*args, **kwargs):
            reservation = kwargs["_reservation"]
            report = {"gists_created": 0}
            await store.finish_dream_run(
                tenant, reservation.run_id, status="completed", report=report
            )
            return report

        with patch("pesto_server.routes.dream.dream_impl", side_effect=fake_dream):
            async with LifespanManager(app) as manager:
                get_app_state().pool.get = lambda *_args: SimpleNamespace(
                    _llm_client=object()
                )
                async with AsyncClient(
                    transport=ASGITransport(app=manager.app), base_url="http://test"
                ) as client:
                    path = f"/dream/runs/{own_run}"
                    assert (await client.get(path)).status_code == 401
                    assert (await client.get(path, headers=admin)).status_code == 200
                    assert (await client.get(path, headers=alice)).json()["report"][
                        "gists_created"
                    ] == 1
                    assert (await client.get(path, headers=bob)).status_code == 404
                    assert (await client.get(path, headers=other)).status_code == 404
                    ns_path = f"/dream/runs/{ns_run}"
                    assert (await client.get(ns_path, headers=alice)).status_code == 200
                    assert (await client.get(ns_path, headers=bob)).status_code == 404
                    assert (await client.get(ns_path, headers=admin)).status_code == 200
                    assert (
                        await client.post(
                            "/dream", headers=alice, json={"namespace_id": ns_id}
                        )
                    ).status_code == 403
                    assert (
                        await client.post(
                            "/dream", headers=bob, json={"namespace_id": ns_id}
                        )
                    ).status_code == 403
                    assert (
                        await client.post(
                            "/dream", headers=other, json={"namespace_id": ns_id}
                        )
                    ).status_code == 404
                    external_run = str(uuid.uuid4())
                    assert await store.start_dream_run(
                        tenant, external_run, agent_id="default"
                    )
                    busy = await client.post("/dream", headers=admin, json={})
                    assert busy.status_code == 409
                    assert busy.json()["detail"]["run_id"] == external_run
                    await store.finish_dream_run(tenant, external_run, status="failed")
                    triggered = await client.post(
                        "/dream",
                        headers=admin,
                        json={"namespace_id": ns_id, "agent_id": "alice"},
                    )
                    assert triggered.status_code == 202, triggered.text
                    run_id = triggered.json()["run_id"]
                    for _ in range(50):
                        polled = await client.get(
                            f"/dream/runs/{run_id}", headers=admin
                        )
                        if polled.json()["status"] == "completed":
                            break
                        await asyncio.sleep(0.01)
                    assert polled.json()["report"] == {"gists_created": 0}
                    listed = await client.get(
                        "/dream/runs",
                        headers=admin,
                        params={"namespace_id": ns_id, "limit": 20},
                    )
                    assert listed.status_code == 200, listed.text
                    listed_ids = [run["run_id"] for run in listed.json()["runs"]]
                    assert run_id in listed_ids
                    assert own_run not in listed_ids
                    private = await client.get(
                        "/dream/runs", headers=admin, params={"agent_id": "alice"}
                    )
                    private_ids = [run["run_id"] for run in private.json()["runs"]]
                    assert own_run in private_ids
                    assert run_id not in private_ids
                    assert (
                        await client.get(
                            "/dream/runs",
                            headers=bob,
                            params={"agent_id": "alice"},
                        )
                    ).status_code == 403
                    assert (
                        await client.get(
                            "/dream/runs", headers=bob, params={"namespace_id": ns_id}
                        )
                    ).status_code == 404
                    assert (
                        await client.get("/status", headers=alice)
                    ).status_code == 403
                    assert (
                        await client.get("/status", headers=admin)
                    ).status_code == 200

    finally:
        await store.close()


async def test_dream_background_pass_persists_report():
    from unittest.mock import AsyncMock

    if not DATABASE_URL:
        pytest.skip("Disposable DATABASE_URL not set")
    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    tenant = "test_dream_" + uuid.uuid4().hex[:8]
    raw = "lk_" + secrets.token_urlsafe(32)
    await store.create_api_key(
        tenant, hashlib.sha256(raw.encode()).hexdigest(), "admin"
    )
    app = create_app(store=store)
    try:
        async with LifespanManager(app) as manager:
            get_app_state().pool._llm_client = AsyncMock()
            async with AsyncClient(
                transport=ASGITransport(app=manager.app), base_url="http://test"
            ) as client:
                headers = {"X-API-Key": raw}
                started = await client.post(
                    "/dream", headers=headers, json={"agent_id": "alice"}
                )
                assert started.status_code == 202, started.text
                run_id = started.json()["run_id"]
                for _ in range(100):
                    result = await client.get(f"/dream/runs/{run_id}", headers=headers)
                    if result.json()["status"] != "running":
                        break
                    await asyncio.sleep(0.02)
                assert result.json()["status"] == "completed", result.text
                assert result.json()["report"]["run_id"] == run_id
    finally:
        await store.close()
