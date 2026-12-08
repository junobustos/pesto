"""HTTP and MCP rebuild_topic_gist uses the shared implementation."""

from __future__ import annotations

import hashlib
import json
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
from pesto_server.app import create_app, get_app_state

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")
_MCP = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


class _LLM:
    async def generate(self, prompt: str, **_kwargs) -> str:
        return json.dumps({"gist": "The rover inspects the pond."})


class _Embedder:
    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[0.02] * 384 for _ in texts]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    opened = PostgresMemoryStore(connection_string=DATABASE_URL)
    await opened.setup()
    yield opened
    await opened.close()


@pytest.fixture
def tenant():
    return f"rebuild_http_{uuid.uuid4().hex[:8]}"


async def _insert_key(store, tenant: str) -> str:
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
                label="rebuild-test",
                agent_id=None,
            )
        )
    return raw_key


@pytest_asyncio.fixture
async def http_client(store):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            yield client


async def test_http_and_mcp_rebuild_topic_gist(store, tenant, http_client):
    admin = await _insert_key(store, tenant)
    headers = {"X-API-Key": admin}
    created_ns = await http_client.post(
        "/namespaces",
        headers=headers,
        json={
            "name": f"wiki-{uuid.uuid4().hex[:8]}",
            "read_policy": "grant",
            "write_policy": "grant",
            "agents": ["writer"],
        },
    )
    assert created_ns.status_code == 201, created_ns.text
    namespace_id = created_ns.json()["namespace_id"]
    created = await http_client.post(
        "/topics",
        headers=headers,
        json={"namespace_id": namespace_id, "slug": "rover", "agent_id": "writer"},
    )
    assert created.status_code == 201, created.text
    await store.add_memory(
        tenant,
        "writer",
        Memory(
            action="the rover inspects the pond",
            reference_frame=ReferenceFrame(entities=["rover"]),
        ),
        {},
        namespace_id=namespace_id,
        topic_id=created.json()["topic_id"],
    )
    base = get_app_state().pool.get(tenant, "writer")
    base._llm_client = _LLM()
    base.embedder = _Embedder()

    rebuilt = await http_client.post(
        "/topics/lookup/rebuild",
        headers=headers,
        json={"namespace_id": namespace_id, "slug": "rover", "agent_id": "writer"},
    )
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["status"] == "published"
    page = await http_client.get(
        "/topics/lookup",
        headers=headers,
        params={"namespace_id": namespace_id, "slug": "rover", "agent_id": "writer"},
    )
    assert page.json()["gist"]["text"] == "The rover inspects the pond."

    mcp_headers = {**_MCP, "X-API-Key": admin}
    mcp_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "rebuild_topic_gist",
            "arguments": {
                "namespace_id": namespace_id,
                "slug": "rover",
                "agent_id": "writer",
            },
        },
    }
    mcp = await http_client.post("/mcp/", headers=mcp_headers, json=mcp_body)
    assert mcp.status_code == 200, mcp.text
    assert "unchanged" in mcp.text
