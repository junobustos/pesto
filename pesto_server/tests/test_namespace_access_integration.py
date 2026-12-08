"""Integration tests for namespace ACL enforcement with real Postgres.

End-to-end through the REST API and MCP tools: namespaces and grants are
created in the database, then requests are made with a real API key and the
enforcement decisions (403/404/200) are asserted against actual grant rows.
Skipped if DATABASE_URL unset.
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
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame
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
    return f"test_acl_{uuid.uuid4().hex[:8]}"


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
                key_hash=key_hash, tenant_id=tenant, label="acl_integration_test"
            )
        )
    return raw_key, tenant


@pytest_asyncio.fixture
async def http_client(store):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            yield client


def _seed_memory(text_: str, goal: str) -> Memory:
    return Memory(
        action=text_,
        reference_frame=ReferenceFrame(
            goals=[goal],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )


async def test_read_only_grant_cannot_write_but_can_read(
    store, api_key_pair, http_client
):
    """An agent granted can_read=True/can_write=False is rejected on POST
    /memories (403) but allowed on GET /memories/search for the same namespace."""
    raw_key, tenant = api_key_pair
    ns = await store.create_namespace(tenant, "ro-ns", "grant", "grant")
    ns_id = ns["namespace_id"]
    await store.grant_agent(ns_id, "reader", True, False)

    write_resp = await http_client.post(
        "/memories",
        headers={"X-API-Key": raw_key},
        json={"content": "attempt", "agent_id": "reader", "namespace_id": ns_id},
    )
    assert write_resp.status_code == 403
    assert "write access" in write_resp.json()["detail"]
    # Nothing was persisted into the namespace
    assert await store.list_action_ids(tenant, namespace_id=ns_id) == []

    read_resp = await http_client.get(
        "/memories/search",
        headers={"X-API-Key": raw_key},
        params={"query": "anything", "agent_id": "reader", "namespace_id": ns_id},
    )
    assert read_resp.status_code == 200


async def test_non_member_cannot_search_grant_namespace(
    store, api_key_pair, http_client
):
    """With read_policy='grant', an agent without a grant gets 403 on search —
    even though a memory exists in the namespace."""
    raw_key, tenant = api_key_pair
    ns = await store.create_namespace(tenant, "private-ns", "grant", "grant")
    ns_id = ns["namespace_id"]
    vec = [0.4] * 384
    await store.add_memory(
        tenant,
        "insider",
        _seed_memory("Insider-only note.", "private-goal"),
        {"goals": [("private-goal", vec)]},
        namespace_id=ns_id,
    )

    resp = await http_client.get(
        "/memories/search",
        headers={"X-API-Key": raw_key},
        params={"query": "note", "agent_id": "outsider", "namespace_id": ns_id},
    )
    assert resp.status_code == 403
    assert "read access" in resp.json()["detail"]


async def test_open_read_policy_allows_any_tenant_agent(
    store, api_key_pair, http_client
):
    """With read_policy='open', a non-member agent of the tenant is allowed
    through the ACL gate to search the namespace (200, not 403) — contrast
    with test_non_member_cannot_search_grant_namespace.

    We assert the ACL outcome, not retrieved content: the /memories/search
    endpoint decomposes the query via the LLM, and CI runs without
    GEMINI_API_KEY by design (integration tests stay deterministic and free).
    Retrieval correctness is covered by the eval suite and the store-level
    activation tests.
    """
    raw_key, tenant = api_key_pair
    ns = await store.create_namespace(tenant, "open-ns", "open", "grant")
    ns_id = ns["namespace_id"]

    from pesto_core.embed import LocalEmbedder

    embedder = LocalEmbedder()
    note = "Open namespace shared finding."
    vec = (await embedder.embed_batch([note]))[0]
    await store.add_memory(
        tenant,
        "author",
        _seed_memory(note, note),
        {"goals": [(note, vec)]},
        namespace_id=ns_id,
    )

    resp = await http_client.get(
        "/memories/search",
        headers={"X-API-Key": raw_key},
        params={
            "query": "shared finding",
            "agent_id": "non-member",
            "namespace_id": ns_id,
        },
    )
    # Allowed through the open-policy ACL — a grant-policy non-member gets 403.
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


async def test_writer_grant_persists_via_rest(store, api_key_pair, http_client):
    """An agent with can_write=True writes through POST /memories and the
    memory lands namespace-scoped in Postgres."""
    raw_key, tenant = api_key_pair
    ns = await store.create_namespace(tenant, "rw-ns", "grant", "grant")
    ns_id = ns["namespace_id"]
    await store.grant_agent(ns_id, "writer", True, True)

    resp = await http_client.post(
        "/memories",
        headers={"X-API-Key": raw_key},
        json={
            "content": "Written through the ACL gate",
            "agent_id": "writer",
            "namespace_id": ns_id,
        },
    )
    assert resp.status_code == 202

    # Fast-ack pipeline: drain the writer's queue before asserting on rows.
    from pesto_server.app import get_app_state

    await get_app_state().pool.get(tenant, "writer").flush()
    action_ids = await store.list_action_ids(tenant, namespace_id=ns_id)
    assert len(action_ids) == 1
    [sg] = await store.get_action_subgraphs(tenant, action_ids)
    assert sg["action_text"] == "Written through the ACL gate"


async def test_unknown_namespace_returns_404(api_key_pair, http_client):
    raw_key, _ = api_key_pair
    resp = await http_client.post(
        "/memories",
        headers={"X-API-Key": raw_key},
        json={
            "content": "x",
            "agent_id": "a",
            "namespace_id": str(uuid.uuid4()),
        },
    )
    assert resp.status_code == 404


async def test_other_tenants_namespace_is_invisible(store, api_key_pair, http_client):
    """A namespace owned by another tenant 404s — even with a valid grant for
    this agent_id string under that other tenant."""
    raw_key, _ = api_key_pair
    other_tenant = f"test_acl_other_{uuid.uuid4().hex[:8]}"
    ns = await store.create_namespace(other_tenant, "foreign-ns", "open", "open")
    await store.grant_agent(ns["namespace_id"], "a", True, True)

    resp = await http_client.get(
        "/memories/search",
        headers={"X-API-Key": raw_key},
        params={"query": "q", "agent_id": "a", "namespace_id": ns["namespace_id"]},
    )
    assert resp.status_code == 404


async def test_mcp_tools_enforce_acl(store, api_key_pair, http_client):
    """MCP add_memory returns an error string for a read-only agent;
    search_memory raises a tool error for a non-member."""
    raw_key, tenant = api_key_pair
    ns = await store.create_namespace(tenant, "mcp-acl-ns", "grant", "grant")
    ns_id = ns["namespace_id"]
    await store.grant_agent(ns_id, "reader", True, False)

    headers = {
        "X-API-Key": raw_key,
        "Accept": "application/json, text/event-stream",
    }
    add_resp = await http_client.post(
        "/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "add_memory",
                "arguments": {
                    "content": "blocked",
                    "agent_id": "reader",
                    "namespace_id": ns_id,
                },
            },
        },
    )
    assert add_resp.status_code == 200
    assert "does not have write access" in add_resp.text
    assert await store.list_action_ids(tenant, namespace_id=ns_id) == []

    search_resp = await http_client.post(
        "/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "search_memory",
                "arguments": {
                    "query": "anything",
                    "agent_id": "outsider",
                    "namespace_id": ns_id,
                },
            },
        },
    )
    assert search_resp.status_code == 200
    assert "does not have read access" in search_resp.text
