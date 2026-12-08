"""Agent binding and the raised namespace cap against Postgres.

A key bound to agent A cannot read or write as agent B on HTTP or MCP.
A key with a NULL agent_id (the pre-binding shape) remains a tenant-admin
key and can. One namespace can hold more than five agents.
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

from pesto_core.long_term.schema import api_keys
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame
from pesto_server.app import create_app

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")
_MCP = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    yield store
    await store.close()


@pytest.fixture
def tenant():
    return f"test_bind_{uuid.uuid4().hex[:8]}"


async def _insert_key(store, tenant: str, *, agent_id: str | None, label: str) -> str:
    raw_key = "lk_" + secrets.token_urlsafe(32)
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        await conn.execute(
            insert(api_keys).values(
                key_hash=hashlib.sha256(raw_key.encode()).hexdigest(),
                tenant_id=tenant,
                label=label,
                agent_id=agent_id,
            )
        )
    return raw_key


@pytest.fixture
async def admin_key(store, tenant):
    return await _insert_key(store, tenant, agent_id=None, label="admin")


@pytest_asyncio.fixture
async def http_client(store):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            yield client


def _seed(text_: str) -> Memory:
    return Memory(
        action=text_,
        reference_frame=ReferenceFrame(
            goals=["shared"],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )


async def test_namespace_accepts_more_than_five_agents(
    store, tenant, admin_key, http_client
):
    headers = {"X-API-Key": admin_key}
    created = await http_client.post(
        "/namespaces",
        headers=headers,
        json={
            "name": f"wiki-{uuid.uuid4().hex[:8]}",
            "read_policy": "grant",
            "write_policy": "grant",
            "agents": [f"agent-{i}" for i in range(12)],
        },
    )
    assert created.status_code == 201, created.text
    namespace_id = created.json()["namespace_id"]
    assert len(created.json()["agents"]) == 12

    extra = await http_client.post(
        f"/namespaces/{namespace_id}/agents",
        headers=headers,
        json={"agent_id": "agent-12", "can_read": True, "can_write": True},
    )
    assert extra.status_code == 200, extra.text
    listed = await store.list_namespace_agents(tenant, namespace_id)
    assert len(listed) == 13


async def test_bound_key_cannot_read_or_write_as_another_agent_integration(
    store, tenant, admin_key, http_client
):
    headers = {"X-API-Key": admin_key}
    minted = await http_client.post(
        "/keys",
        headers=headers,
        json={"label": "agent-a", "agent_id": "agent-a"},
    )
    assert minted.status_code == 201, minted.text
    raw_a = minted.json()["api_key"]
    assert minted.json()["key"]["agent_id"] == "agent-a"

    who = await http_client.get("/tenant", headers={"X-API-Key": raw_a})
    assert who.status_code == 200
    assert who.json()["agent_id"] == "agent-a"
    assert who.json()["key_scope"] == "agent"

    vec = [0.2] * 384
    embeddings = {"goals": [("shared", vec)]}
    await store.add_memory(
        tenant, "agent-a", _seed("Alpha keeps the green notebook."), embeddings
    )
    await store.add_memory(
        tenant, "agent-b", _seed("Beta keeps the red notebook."), embeddings
    )

    a_headers = {"X-API-Key": raw_a}
    own = await http_client.get(
        "/memories", headers=a_headers, params={"agent_id": "agent-a"}
    )
    assert own.status_code == 200
    assert any("green notebook" in row["text"] for row in own.json())

    stolen = await http_client.get(
        "/memories", headers=a_headers, params={"agent_id": "agent-b"}
    )
    assert stolen.status_code == 403
    assert "agent-b" in stolen.json()["detail"]

    search = await http_client.get(
        "/memories/search",
        headers=a_headers,
        params={"query": "notebook", "agent_id": "agent-b"},
    )
    assert search.status_code == 403

    write = await http_client.post(
        "/memories",
        headers=a_headers,
        json={"content": "written as beta", "agent_id": "agent-b"},
    )
    assert write.status_code == 403
    assert await store.list_action_ids(tenant, agent_id="agent-b")

    mcp_headers = {**_MCP, "X-API-Key": raw_a}
    mcp_write = await http_client.post(
        "/mcp/",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "add_memory",
                "arguments": {"content": "mcp spoof", "agent_id": "agent-b"},
            },
        },
    )
    assert mcp_write.status_code == 403
    mcp_read = await http_client.post(
        "/mcp/",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "search_memory",
                "arguments": {"query": "notebook", "agent_id": "agent-b"},
            },
        },
    )
    assert mcp_read.status_code == 403

    # The NULL-agent_id key still acts as any agent.
    admin_read = await http_client.get(
        "/memories", headers=headers, params={"agent_id": "agent-b"}
    )
    assert admin_read.status_code == 200
    assert any("red notebook" in row["text"] for row in admin_read.json())
    admin_tenant = await http_client.get("/tenant", headers=headers)
    assert admin_tenant.json()["agent_id"] is None
    assert admin_tenant.json()["key_scope"] == "tenant"


def _memory_not_found(memory_id: int) -> dict:
    return {"detail": f"Memory {memory_id} not found"}


async def test_bound_key_cannot_delete_or_trace_another_agents_memory(
    store, tenant, admin_key, http_client
):
    """By-id delete, trace, pin, and relation stay inside the bound agent.

    A tenant-admin key can still reach every memory in the tenant. A bound
    key's denial uses the same response as an id that does not exist.
    """
    headers = {"X-API-Key": admin_key}
    minted = await http_client.post(
        "/keys",
        headers=headers,
        json={"label": "agent-a", "agent_id": "agent-a"},
    )
    assert minted.status_code == 201, minted.text
    raw_a = minted.json()["api_key"]
    a_headers = {"X-API-Key": raw_a}

    created = await http_client.post(
        "/namespaces",
        headers=headers,
        json={
            "name": f"shared-{uuid.uuid4().hex[:8]}",
            "read_policy": "open",
            "write_policy": "open",
            "agents": ["agent-a", "agent-b"],
        },
    )
    assert created.status_code == 201, created.text
    namespace_id = created.json()["namespace_id"]

    vec = [0.2] * 384
    embeddings = {"goals": [("shared", vec)]}
    alpha = await store.add_memory(
        tenant, "agent-a", _seed("Alpha keeps the green notebook."), embeddings
    )
    beta = await store.add_memory(
        tenant, "agent-b", _seed("Beta keeps the red notebook."), embeddings
    )
    shared = await store.add_memory(
        tenant,
        "agent-b",
        _seed("Beta wrote the shared shed note."),
        embeddings,
        namespace_id=namespace_id,
    )
    alpha_id = alpha["action_id"]
    beta_id = beta["action_id"]
    shared_id = shared["action_id"]
    missing_id = 2_000_000_001

    assert await store.delete_memory(tenant, beta_id, agent_id="agent-a") is False
    assert beta_id in await store.list_action_ids(tenant, agent_id="agent-b")
    assert await store.get_memory_trace(tenant, beta_id, agent_id="agent-a") is None
    own_trace = await store.get_memory_trace(tenant, alpha_id, agent_id="agent-a")
    assert own_trace is not None
    assert "green notebook" in own_trace["text"]
    admin_trace = await store.get_memory_trace(tenant, beta_id)
    assert admin_trace is not None
    assert "red notebook" in admin_trace["text"]

    denied_trace = await http_client.get(
        f"/memories/{beta_id}/trace", headers=a_headers
    )
    missing_trace = await http_client.get(
        f"/memories/{missing_id}/trace", headers=a_headers
    )
    assert denied_trace.status_code == missing_trace.status_code == 404
    assert denied_trace.json() == _memory_not_found(beta_id)
    assert missing_trace.json() == _memory_not_found(missing_id)
    assert "red notebook" not in denied_trace.text
    assert "shed note" not in denied_trace.text

    own = await http_client.get(f"/memories/{alpha_id}/trace", headers=a_headers)
    assert own.status_code == 200
    assert "green notebook" in own.json()["text"]

    shared_trace = await http_client.get(
        f"/memories/{shared_id}/trace", headers=a_headers
    )
    assert shared_trace.status_code == 404
    assert shared_trace.json() == _memory_not_found(shared_id)
    assert "shed note" not in shared_trace.text

    denied_delete = await http_client.delete(f"/memories/{beta_id}", headers=a_headers)
    missing_delete = await http_client.delete(
        f"/memories/{missing_id}", headers=a_headers
    )
    assert denied_delete.status_code == missing_delete.status_code == 404
    assert denied_delete.json() == _memory_not_found(beta_id)
    assert missing_delete.json() == _memory_not_found(missing_id)
    assert beta_id in await store.list_action_ids(tenant, agent_id="agent-b")

    shared_delete = await http_client.delete(
        f"/memories/{shared_id}", headers=a_headers
    )
    assert shared_delete.status_code == 404
    assert shared_delete.json() == _memory_not_found(shared_id)
    assert shared_id in await store.list_action_ids(tenant, namespace_id=namespace_id)

    denied_pin = await http_client.post(f"/memories/{beta_id}/pin", headers=a_headers)
    missing_pin = await http_client.post(
        f"/memories/{missing_id}/pin", headers=a_headers
    )
    assert denied_pin.status_code == missing_pin.status_code == 404
    assert denied_pin.json() == missing_pin.json() == {"detail": "memory not found"}

    denied_relation = await http_client.post(
        "/relations",
        headers=a_headers,
        json={
            "from_action_id": alpha_id,
            "to_action_id": beta_id,
            "relation_type": "supersedes",
        },
    )
    missing_relation = await http_client.post(
        "/relations",
        headers=a_headers,
        json={
            "from_action_id": alpha_id,
            "to_action_id": missing_id,
            "relation_type": "supersedes",
        },
    )
    assert denied_relation.status_code == missing_relation.status_code == 404
    assert (
        denied_relation.json()
        == missing_relation.json()
        == {"detail": "memory not found"}
    )

    mcp_headers = {**_MCP, "X-API-Key": raw_a}

    def _pin(action_id: int, *, agent_id: str | None, rpc_id: int) -> dict:
        arguments: dict = {"action_id": action_id}
        if agent_id is not None:
            arguments["agent_id"] = agent_id
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": "pin_memory", "arguments": arguments},
        }

    spoof_real = await http_client.post(
        "/mcp/", headers=mcp_headers, json=_pin(beta_id, agent_id="agent-b", rpc_id=1)
    )
    spoof_missing = await http_client.post(
        "/mcp/",
        headers=mcp_headers,
        json=_pin(missing_id, agent_id="agent-b", rpc_id=1),
    )
    assert spoof_real.status_code == spoof_missing.status_code == 403
    assert spoof_real.json() == spoof_missing.json()
    assert "red notebook" not in spoof_real.text

    hidden_pin = await http_client.post(
        "/mcp/", headers=mcp_headers, json=_pin(beta_id, agent_id=None, rpc_id=2)
    )
    hidden_missing = await http_client.post(
        "/mcp/", headers=mcp_headers, json=_pin(missing_id, agent_id=None, rpc_id=2)
    )
    assert "red notebook" not in hidden_pin.text
    assert "cannot modify another" not in hidden_pin.text
    assert "memory not found" in hidden_pin.text
    assert "memory not found" in hidden_missing.text

    async with store._engine.connect() as conn:
        pinned = (
            await conn.execute(
                text("SELECT pinned_at FROM actions WHERE id = :id"),
                {"id": beta_id},
            )
        ).scalar()
    assert pinned is None

    admin_http_trace = await http_client.get(
        f"/memories/{beta_id}/trace", headers=headers
    )
    assert admin_http_trace.status_code == 200
    assert "red notebook" in admin_http_trace.json()["text"]
    admin_shared = await http_client.get(
        f"/memories/{shared_id}/trace", headers=headers
    )
    assert admin_shared.status_code == 200
    assert "shed note" in admin_shared.json()["text"]

    admin_delete = await http_client.delete(f"/memories/{beta_id}", headers=headers)
    assert admin_delete.status_code == 200
    assert admin_delete.json() == {"deleted": beta_id}
    assert beta_id not in await store.list_action_ids(tenant, agent_id="agent-b")

    own_delete = await http_client.delete(f"/memories/{alpha_id}", headers=a_headers)
    assert own_delete.status_code == 200
    assert own_delete.json() == {"deleted": alpha_id}
    assert alpha_id not in await store.list_action_ids(tenant, agent_id="agent-a")


async def test_bound_query_and_agent_listing_is_scoped(
    store, tenant, admin_key, http_client
):
    raw = await _insert_key(store, tenant, agent_id="reader", label="bound")
    for agent in ("reader", "other"):
        await store.log_query(
            tenant,
            agent_id=agent,
            namespace_id=None,
            query_text=f"query {agent}",
            query_rf=None,
            results=[],
            top_k=3,
        )
    outsider_tenant = f"test_bind_{uuid.uuid4().hex[:8]}"
    outsider_key = await _insert_key(
        store, outsider_tenant, agent_id="reader", label="other-tenant"
    )
    await store.log_query(
        outsider_tenant,
        agent_id="reader",
        namespace_id=None,
        query_text="other tenant query",
        query_rf=None,
        results=[],
        top_k=3,
    )
    embedding = {"goals": [("shared", [0.2] * 384)]}
    for agent in ("reader", "other"):
        await store.add_memory(tenant, agent, _seed(f"Memory for {agent}"), embedding)
    bound = {"X-API-Key": raw}
    admin = {"X-API-Key": admin_key}
    own = await http_client.get("/queries", headers=bound)
    all_queries = await http_client.get("/queries", headers=admin)
    assert [q["agent_id"] for q in own.json()] == ["reader"]
    assert {q["agent_id"] for q in all_queries.json()} == {"reader", "other"}
    assert all(q["query_text"] != "other tenant query" for q in all_queries.json())
    outsider = await http_client.get("/queries", headers={"X-API-Key": outsider_key})
    assert [q["query_text"] for q in outsider.json()] == ["other tenant query"]
    admin_agents = await http_client.get("/agents", headers=admin)
    assert set(admin_agents.json()["agents"]) == {"reader", "other"}
    assert (await http_client.get("/agents", headers=bound)).json() == {
        "agents": ["reader"]
    }
    assert (await http_client.get("/queries")).status_code == 401
    assert (await http_client.get("/agents")).status_code == 401


async def test_bound_key_reads_shared_not_private_memory(
    store, tenant, http_client, monkeypatch
):
    from unittest.mock import AsyncMock

    from pesto_server.app import get_app_state

    writer_key = await _insert_key(store, tenant, agent_id="writer", label="writer")
    reader_key = await _insert_key(store, tenant, agent_id="reader", label="reader")
    ns = await store.create_namespace(tenant, "shared", "open", "open")
    namespace_id = ns["namespace_id"]
    rf = _seed("unused").reference_frame
    monkeypatch.setattr(
        "pesto_core.reference_frame.generate_reference_frame",
        AsyncMock(return_value=rf),
    )
    state = get_app_state()
    state.pool._embedder.embed = AsyncMock(return_value=[0.2] * 384)
    state.pool._embedder.embed_batch = AsyncMock(
        side_effect=lambda texts: [[0.2] * 384 for _ in texts]
    )
    writer = {"X-API-Key": writer_key}
    reader = {"X-API-Key": reader_key}
    shared_write = await http_client.post(
        "/memories",
        headers=writer,
        json={"content": "Shared synthetic note", "namespace_id": namespace_id},
    )
    private_write = await http_client.post(
        "/memories", headers=writer, json={"content": "Private synthetic note"}
    )
    assert shared_write.status_code == private_write.status_code == 202
    await state.pool.get(tenant, "writer").flush()
    rows = await http_client.get(
        "/memories", headers=reader, params={"namespace_id": namespace_id}
    )
    assert rows.status_code == 200
    assert any(row["text"] == "Shared synthetic note" for row in rows.json())
    search = await http_client.get(
        "/memories/search",
        headers=reader,
        params={"query": "synthetic note", "namespace_id": namespace_id},
    )
    assert search.status_code == 200
    assert any(row["text"] == "Shared synthetic note" for row in search.json())
    private_rows = await http_client.get("/memories", headers=reader)
    assert all(row["text"] != "Private synthetic note" for row in private_rows.json())
    private_search = await http_client.get(
        "/memories/search", headers=reader, params={"query": "synthetic note"}
    )
    assert private_search.status_code == 200
    assert all(row["text"] != "Private synthetic note" for row in private_search.json())


async def test_dream_rows_are_admin_only_for_trace_and_delete(
    store, tenant, admin_key, http_client
):
    from pesto_core.long_term.schema import DREAM_AGENT_SENTINEL

    raw = await _insert_key(store, tenant, agent_id="reader", label="bound")
    row = await store.add_memory(
        tenant,
        DREAM_AGENT_SENTINEL,
        _seed("Synthetic dream"),
        {"goals": [("shared", [0.2] * 384)]},
    )
    path = f"/memories/{row['action_id']}"
    bound = {"X-API-Key": raw}
    admin = {"X-API-Key": admin_key}
    assert (await http_client.get(path + "/trace", headers=bound)).status_code == 404
    assert (await http_client.delete(path, headers=bound)).status_code == 404
    assert (await http_client.get(path + "/trace", headers=admin)).status_code == 200
    assert (await http_client.delete(path, headers=admin)).status_code == 200


async def test_shared_dream_rows_remain_admin_only(
    store, tenant, admin_key, http_client
):
    from pesto_core.long_term.schema import DREAM_AGENT_SENTINEL

    raw = await _insert_key(store, tenant, agent_id="reader", label="bound")
    ns = await store.create_namespace(tenant, "dreams", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "reader", True, True)
    row = await store.add_memory(
        tenant,
        DREAM_AGENT_SENTINEL,
        _seed("Synthetic shared dream"),
        {"goals": [("shared", [0.2] * 384)]},
        namespace_id=ns["namespace_id"],
    )
    path = f"/memories/{row['action_id']}"
    reader = {"X-API-Key": raw}
    admin = {"X-API-Key": admin_key}
    assert (await http_client.get(path + "/trace", headers=reader)).status_code == 404
    assert (await http_client.delete(path, headers=reader)).status_code == 404
    assert (await http_client.get(path + "/trace", headers=admin)).status_code == 200
    assert (await http_client.delete(path, headers=admin)).status_code == 200
