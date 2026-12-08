"""HTTP-level write-pipeline integration tests with real Postgres.

Validates the 202 fast-ack contract end to end: POST /memories and
POST /memories/batch accept quickly, the background pipeline persists, and
the app lifespan drains pending writes on shutdown. Skipped if DATABASE_URL
unset.
"""

import hashlib
import os
import secrets
import uuid

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, text

from pesto_core.long_term.postgres_store import PostgresMemoryStore
from pesto_core.long_term.schema import api_keys
from pesto_server.app import create_app

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    yield store
    await store.close()


@pytest.fixture
def tenant():
    return f"test_wpipe_{uuid.uuid4().hex[:8]}"


@pytest.fixture
async def api_key_pair(store, tenant):
    raw_key = "lk_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        await conn.execute(
            insert(api_keys).values(
                key_hash=key_hash, tenant_id=tenant, label="wpipe_integration_test"
            )
        )
    return raw_key, tenant


async def _drain(tenant: str, agent_id: str = "default") -> None:
    from pesto_server.app import get_app_state

    await get_app_state().pool.get(tenant, agent_id).flush()


async def test_post_memories_returns_202_then_persists_integration(store, api_key_pair):
    raw_key, tenant = api_key_pair
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/memories",
                headers={"X-API-Key": raw_key},
                json={"content": "Queued through the pipeline"},
            )
            assert resp.status_code == 202
            assert resp.json() == {"queued": True}

            await _drain(tenant)
            action_ids = await store.list_action_ids(tenant, agent_id="default")
            assert len(action_ids) == 1
            [sg] = await store.get_action_subgraphs(tenant, action_ids)
            assert sg["action_text"] == "Queued through the pipeline"

            search = await client.get(
                "/memories/search",
                headers={"X-API-Key": raw_key},
                params={"query": "queued pipeline"},
            )
            assert search.status_code == 200


async def test_batch_endpoint_persists_all_integration(store, api_key_pair):
    raw_key, tenant = api_key_pair
    app = create_app(store=store)
    contents = [f"Batch pipeline memory {i}" for i in range(5)]

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/memories/batch",
                headers={"X-API-Key": raw_key},
                json={"contents": contents},
            )
            assert resp.status_code == 202
            assert resp.json() == {"queued": 5}

            await _drain(tenant)
            action_ids = await store.list_action_ids(tenant, agent_id="default")
            assert len(action_ids) == 5
            subgraphs = await store.get_action_subgraphs(tenant, sorted(action_ids))
            assert [sg["action_text"] for sg in subgraphs] == contents


async def test_batch_into_namespace_respects_acl_and_scoping_integration(
    store, api_key_pair
):
    raw_key, tenant = api_key_pair
    ns = await store.create_namespace(tenant, "wpipe-ns", "grant", "grant")
    ns_id = ns["namespace_id"]
    await store.grant_agent(ns_id, "writer", True, True)
    await store.grant_agent(ns_id, "reader", True, False)
    app = create_app(store=store)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            denied = await client.post(
                "/memories/batch",
                headers={"X-API-Key": raw_key},
                json={
                    "contents": ["should not land"],
                    "agent_id": "reader",
                    "namespace_id": ns_id,
                },
            )
            assert denied.status_code == 403

            allowed = await client.post(
                "/memories/batch",
                headers={"X-API-Key": raw_key},
                json={
                    "contents": ["ns batch one", "ns batch two"],
                    "agent_id": "writer",
                    "namespace_id": ns_id,
                },
            )
            assert allowed.status_code == 202

            await _drain(tenant, "writer")
            ns_ids = await store.list_action_ids(tenant, namespace_id=ns_id)
            assert len(ns_ids) == 2
            # Nothing leaked into the writer's agent scope.
            agent_ids = await store.list_action_ids(tenant, agent_id="writer")
            assert agent_ids == []


async def test_lifespan_shutdown_drains_queue_integration(store, api_key_pair):
    """Exiting the lifespan (pool.aclose) best-effort drains still-queued
    writes. shutdown_timeout exceeds the pool's 8s drain budget — asgi_lifespan
    otherwise caps shutdown at 5s, shorter than a real Cloud Run SIGTERM grace.
    (Durability does not depend on this drain — see the crash-recovery test —
    it just makes the memory promptly available.)"""
    raw_key, tenant = api_key_pair
    app = create_app(store=store)

    async with LifespanManager(app, shutdown_timeout=20) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/memories",
                headers={"X-API-Key": raw_key},
                json={"content": "Persisted by shutdown drain"},
            )
            assert resp.status_code == 202
            # No explicit drain — shutdown must do it.

    action_ids = await store.list_action_ids(tenant, agent_id="default")
    assert len(action_ids) == 1
    [sg] = await store.get_action_subgraphs(tenant, action_ids)
    assert sg["action_text"] == "Persisted by shutdown drain"


async def test_crash_before_drain_then_recovered_by_next_instance_integration(
    store, api_key_pair
):
    """The durability guarantee: a memory acked (202) but not yet persisted
    survives a hard crash. We simulate the crash by abandoning the first app's
    queue (enqueue directly, no worker drain), then a fresh app instance over
    the same DB recovers and persists it."""
    raw_key, tenant = api_key_pair

    # Acked-but-unpersisted state: a committed inbox row with no worker run —
    # exactly what a crash between 202 and persist leaves behind.
    await store.enqueue_inbox(tenant, "default", "acked before the crash", None)
    assert await store.list_action_ids(tenant, agent_id="default") == []

    # A new process starts: fresh app/pool over the same database. Its worker
    # runs crash-recovery and drains the orphaned row on flush.
    app = create_app(store=store)
    async with LifespanManager(app):
        from pesto_server.app import get_app_state

        await get_app_state().pool.get(tenant, "default").flush()

    action_ids = await store.list_action_ids(tenant, agent_id="default")
    assert len(action_ids) == 1
    [sg] = await store.get_action_subgraphs(tenant, action_ids)
    assert sg["action_text"] == "acked before the crash"
