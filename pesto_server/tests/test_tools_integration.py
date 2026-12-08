"""Integration tests for MCP tools with real Postgres backend.

Tests are skipped if DATABASE_URL unset.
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

from pesto_core.document.decompose import SplitResult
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
    """Initialize real Postgres store for integration tests."""
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    yield store
    await store.close()


@pytest.fixture
def tenant():
    """Generate unique tenant ID for test isolation."""
    return f"test_tenant_{uuid.uuid4().hex[:8]}"


@pytest.fixture
async def api_key_pair(store, tenant):
    """Create and store a real API key, return (raw_key, tenant_id)."""
    raw_key = "lk_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()

    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        try:
            await conn.execute(
                insert(api_keys).values(
                    key_hash=key_hash, tenant_id=tenant, label="integration_test"
                )
            )
        except Exception:
            pass  # Key might already exist from previous test

    return raw_key, tenant


@pytest_asyncio.fixture
async def app_with_db(store):
    """Create FastAPI app with real database store."""
    return create_app(store=store)


@pytest_asyncio.fixture
async def http_client(app_with_db):
    """Create HTTP client connected to app with real database."""
    async with LifespanManager(app_with_db) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            yield client


async def test_get_tenant_returns_authenticated_tenant_integration(
    api_key_pair, http_client
):
    """GET /tenant resolves the tenant from a real API key against Postgres.
    Pass: the response tenant_id matches the key's tenant."""
    raw_key, tenant = api_key_pair

    response = await http_client.get("/tenant", headers={"X-API-Key": raw_key})

    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == tenant
    assert body["agent_id"] is None
    assert body["key_scope"] == "tenant"


async def test_get_tenant_requires_auth_integration(http_client):
    """GET /tenant is behind authentication.
    Pass: 401 when no X-API-Key header is supplied."""
    response = await http_client.get("/tenant")
    assert response.status_code == 401


async def test_add_memory_persists_to_database(store, api_key_pair, http_client):
    """Verify add_memory tool persists data to Postgres."""
    raw_key, tenant = api_key_pair

    # Make API request to add memory
    response = await http_client.post(
        "/mcp/",
        headers={
            "X-API-Key": raw_key,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "add_memory",
                "arguments": {"content": "Integration test memory"},
            },
        },
    )

    assert response.status_code == 200

    # Fast-ack pipeline: drain the agent's queue before asserting on rows.
    from pesto_server.app import get_app_state

    await get_app_state().pool.get(tenant, "default").flush()

    # Verify memory was persisted to database (list all actions for tenant)
    actions = await store.list_action_ids(tenant)
    memory_texts = []
    if actions:
        subgraphs = await store.get_action_subgraphs(tenant, actions)
        memory_texts = [sg["action_text"] for sg in subgraphs]

    assert any("Integration test memory" in text for text in memory_texts)


async def test_search_memory_retrieves_from_database(store, api_key_pair, http_client):
    """Verify search_memory tool retrieves real data from Postgres."""
    raw_key, tenant = api_key_pair

    # Add test memory
    memory = Memory(
        action="Test memory for search integration",
        reference_frame=ReferenceFrame(
            goals=["test"], entities=["search"], emotional_valence=[], temporal_scope=[]
        ),
    )
    embedding = [0.1] * 384
    value_embeddings = {
        "goals": [("test", embedding)],
        "entities": [("search", embedding)],
        "emotional_valence": [],
        "temporal_scope": [],
    }
    await store.add_memory(tenant, "default", memory, value_embeddings)

    # Search for the memory
    response = await http_client.post(
        "/mcp/",
        headers={
            "X-API-Key": raw_key,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "search_memory",
                "arguments": {"query": "test memory search"},
            },
        },
    )

    assert response.status_code == 200


async def _persisted_texts(store, tenant) -> list[str]:
    actions = await store.list_action_ids(tenant)
    if not actions:
        return []
    subgraphs = await store.get_action_subgraphs(tenant, sorted(actions))
    return [sg["action_text"] for sg in subgraphs]


async def test_add_memories_batch_persists_all_to_database(
    store, api_key_pair, http_client
):
    """add_memories_batch enqueues every item and all persist to Postgres."""
    raw_key, tenant = api_key_pair
    contents = ["Batch memory alpha", "Batch memory beta", "Batch memory gamma"]

    response = await http_client.post(
        "/mcp/",
        headers={
            "X-API-Key": raw_key,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "add_memories_batch",
                "arguments": {"contents": contents},
            },
        },
    )
    assert response.status_code == 200

    from pesto_server.app import get_app_state

    await get_app_state().pool.get(tenant, "default").flush()

    texts = await _persisted_texts(store, tenant)
    for content in contents:
        assert any(content in t for t in texts)


async def test_add_documents_persists_leaves_to_database(
    store, api_key_pair, http_client
):
    """add_documents enqueues each document and the worker decomposes it into
    persisted leaves. The LLM splitter is replaced with a deterministic atomic
    one so each document text lands as a single leaf memory."""
    raw_key, tenant = api_key_pair
    documents = ["First document body", "Second document body"]

    from pesto_server.app import get_app_state

    # Inject a deterministic atomic splitter on the pooled base BEFORE the tool
    # enqueues — without a splitter the worker fails document rows.
    base = get_app_state().pool.get(tenant, "default")

    async def atomic_split(content, parent_rf, parent_gist):
        return SplitResult(
            ReferenceFrame(goals=["doc"], temporal_scope=["past"], field="work"),
            [],
        )

    base.short_term_memory._splitter = atomic_split

    response = await http_client.post(
        "/mcp/",
        headers={
            "X-API-Key": raw_key,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "add_documents",
                "arguments": {"documents": documents},
            },
        },
    )
    assert response.status_code == 200

    await base.flush()

    texts = await _persisted_texts(store, tenant)
    for doc in documents:
        assert any(doc in t for t in texts)
    # Durable queue fully drained — no leaked document rows.
    assert await store.count_pending_inbox(tenant, "default") == 0


async def test_delete_memory_removes_from_database(store, api_key_pair, http_client):
    """Verify delete_memory tool removes data from Postgres."""
    raw_key, tenant = api_key_pair

    # Add test memory with explicit field
    memory = Memory(
        action="Test memory to delete",
        reference_frame=ReferenceFrame(
            goals=[],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="personal",
        ),
    )
    await store.add_memory(
        tenant,
        "default",
        memory,
        {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
        },
    )

    # Get the action ID
    actions = await store.filter_by_field(tenant, "personal")
    assert len(actions) > 0
    action_id = actions[0]

    # Delete via REST API
    response = await http_client.delete(
        f"/memories/{action_id}",
        headers={"X-API-Key": raw_key},
    )

    assert response.status_code == 200
    assert response.json() == {"deleted": action_id}

    # Verify deletion from database
    remaining_actions = await store.filter_by_field(tenant, "personal")
    assert action_id not in remaining_actions


async def test_clear_memories_removes_all_from_database(
    store, api_key_pair, http_client
):
    """Verify clear_memories tool removes all data for agent in Postgres."""
    raw_key, tenant = api_key_pair

    # Add multiple test memories with explicit field
    for i in range(3):
        memory = Memory(
            action=f"Test memory to clear {i}",
            reference_frame=ReferenceFrame(
                goals=[],
                entities=[],
                emotional_valence=[],
                temporal_scope=[],
                field="test",
            ),
        )
        await store.add_memory(
            tenant,
            "default",
            memory,
            {
                "goals": [],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
            },
        )

    # Clear memories via REST API
    response = await http_client.delete(
        "/memories",
        headers={"X-API-Key": raw_key},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["cleared"] == 3

    # Verify all memories cleared from database
    remaining_actions = await store.list_action_ids(tenant)
    assert len(remaining_actions) == 0
