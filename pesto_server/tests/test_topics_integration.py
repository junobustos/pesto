"""HTTP and MCP topic access: lookup, gist CAS, pins, relations, and keys.

get_topic is asserted not to call an embedding model or a language model.
"""

from __future__ import annotations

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

    opened = PostgresMemoryStore(connection_string=DATABASE_URL)
    await opened.setup()
    yield opened
    await opened.close()


@pytest.fixture
def tenant():
    return f"topic_http_{uuid.uuid4().hex[:8]}"


async def _insert_key(store, tenant: str, *, agent_id: str | None) -> str:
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
                label="topic-test",
                agent_id=agent_id,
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


def _mcp(name: str, arguments: dict, key: str) -> tuple[dict, dict]:
    return (
        {**_MCP, "X-API-Key": key},
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )


async def test_topic_http_and_mcp_round_trip(store, tenant, http_client, monkeypatch):
    admin = await _insert_key(store, tenant, agent_id=None)
    headers = {"X-API-Key": admin}
    created_ns = await http_client.post(
        "/namespaces",
        headers=headers,
        json={
            "name": f"wiki-{uuid.uuid4().hex[:8]}",
            "read_policy": "grant",
            "write_policy": "grant",
            "agents": ["writer", "reader"],
        },
    )
    assert created_ns.status_code == 201, created_ns.text
    namespace_id = created_ns.json()["namespace_id"]
    await http_client.post(
        f"/namespaces/{namespace_id}/agents",
        headers=headers,
        json={"agent_id": "reader", "can_read": True, "can_write": False},
    )

    missing = await http_client.post(
        "/topics", json={"namespace_id": namespace_id, "slug": "rover"}
    )
    assert missing.status_code == 401

    created = await http_client.post(
        "/topics",
        headers=headers,
        json={
            "namespace_id": namespace_id,
            "slug": "entities/rover",
            "title": "Rover",
            "agent_id": "writer",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["slug"] == "entities/rover"

    bad_slug = await http_client.post(
        "/topics",
        headers=headers,
        json={"namespace_id": namespace_id, "slug": "Rover", "agent_id": "writer"},
    )
    assert bad_slug.status_code == 422

    renamed = await http_client.patch(
        "/topics/lookup",
        headers=headers,
        json={
            "namespace_id": namespace_id,
            "slug": "entities/rover",
            "new_slug": "rover",
            "agent_id": "writer",
        },
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["slug"] == "rover"

    listed = await http_client.get(
        "/topics",
        headers=headers,
        params={"namespace_id": namespace_id, "agent_id": "reader"},
    )
    assert listed.status_code == 200
    assert [row["slug"] for row in listed.json()["topics"]] == ["rover"]

    denied = await http_client.put(
        "/topics/lookup/gist",
        headers=headers,
        json={
            "namespace_id": namespace_id,
            "slug": "rover",
            "gist": "reader cannot write",
            "expected_revision": 0,
            "agent_id": "reader",
        },
    )
    assert denied.status_code == 403

    gist = await http_client.put(
        "/topics/lookup/gist",
        headers=headers,
        json={
            "namespace_id": namespace_id,
            "slug": "rover",
            "gist": "The rover inspects the pond.",
            "expected_revision": 0,
            "agent_id": "writer",
        },
    )
    assert gist.status_code == 200, gist.text
    assert gist.json()["gist_revision"] == 1

    conflict = await http_client.put(
        "/topics/lookup/gist",
        headers=headers,
        json={
            "namespace_id": namespace_id,
            "slug": "rover",
            "gist": "overwrite",
            "expected_revision": 0,
            "agent_id": "writer",
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["gist_revision"] == 1

    # Attach through the HTTP write path. The worker must not need an LLM.
    from pesto_server.app import get_app_state

    base = get_app_state().pool.get(tenant, "writer")

    async def _empty_rf(_action: str) -> ReferenceFrame:
        return ReferenceFrame()

    base.short_term_memory._rf_generator = _empty_rf
    queued = await http_client.post(
        "/memories",
        headers=headers,
        json={
            "content": "wheel encoder reads 12 ticks",
            "namespace_id": namespace_id,
            "agent_id": "writer",
            "topic_slug": "rover",
        },
    )
    assert queued.status_code == 202, queued.text
    await base.flush()

    calls = {"llm": 0, "embed": 0}

    async def _llm(*_args, **_kwargs):
        calls["llm"] += 1
        raise AssertionError("get_topic called an LLM")

    async def _embed(*_args, **_kwargs):
        calls["embed"] += 1
        raise AssertionError("get_topic called an embedder")

    monkeypatch.setattr(
        "pesto_core.reference_frame.logic.generate_reference_frame", _llm
    )
    monkeypatch.setattr("pesto_core.embed.local_client.LocalEmbedder.embed", _embed)
    monkeypatch.setattr(
        "pesto_core.embed.local_client.LocalEmbedder.embed_batch", _embed
    )

    page = await http_client.get(
        "/topics/lookup",
        headers=headers,
        params={"namespace_id": namespace_id, "slug": "rover", "agent_id": "reader"},
    )
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["gist"]["text"] == "The rover inspects the pond."
    assert body["gist"]["provenance"]["source_type"] == "derived"
    assert [item["text"] for item in body["evidence"]] == [
        "wheel encoder reads 12 ticks"
    ]
    assert calls == {"llm": 0, "embed": 0}

    evidence_id = body["evidence"][0]["action_id"]
    gist_id = body["gist"]["action_id"]
    relation = await http_client.post(
        "/relations",
        headers=headers,
        json={
            "from_action_id": gist_id,
            "to_action_id": evidence_id,
            "relation_type": "supersedes",
            "agent_id": "writer",
        },
    )
    assert relation.status_code == 201, relation.text
    noted = await http_client.get(
        "/topics/lookup",
        headers=headers,
        params={"namespace_id": namespace_id, "slug": "rover", "agent_id": "reader"},
    )
    evidence = noted.json()["evidence"][0]
    assert evidence["superseded"] is True
    assert evidence["relations"][0]["type"] == "supersedes"

    mcp_headers, mcp_body = _mcp(
        "get_topic",
        {"namespace_id": namespace_id, "slug": "rover", "agent_id": "reader"},
        admin,
    )
    mcp_page = await http_client.post("/mcp/", headers=mcp_headers, json=mcp_body)
    assert mcp_page.status_code == 200, mcp_page.text
    assert "The rover inspects the pond." in mcp_page.text
    assert "wheel encoder reads 12 ticks" in mcp_page.text
    assert calls == {"llm": 0, "embed": 0}

    pinned = await http_client.post(
        "/memories/" + str(evidence_id) + "/pin",
        headers=headers,
        params={"agent_id": "writer"},
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["pinned"] is True


async def test_bound_key_cannot_act_as_another_agent(store, tenant, http_client):
    raw = await _insert_key(store, tenant, agent_id="writer")
    admin = await _insert_key(store, tenant, agent_id=None)
    headers = {"X-API-Key": raw}
    created_ns = await http_client.post(
        "/namespaces",
        headers={"X-API-Key": admin},
        json={
            "name": f"wiki-{uuid.uuid4().hex[:8]}",
            "read_policy": "grant",
            "write_policy": "grant",
            "agents": ["writer"],
        },
    )
    assert created_ns.status_code == 201, created_ns.text
    namespace_id = created_ns.json()["namespace_id"]

    spoof = await http_client.post(
        "/topics",
        headers=headers,
        json={"namespace_id": namespace_id, "slug": "rover", "agent_id": "other"},
    )
    assert spoof.status_code == 403

    own = await http_client.post(
        "/topics",
        headers=headers,
        json={"namespace_id": namespace_id, "slug": "rover"},
    )
    assert own.status_code == 201, own.text

    mcp_headers, mcp_body = _mcp(
        "get_topic",
        {"namespace_id": namespace_id, "slug": "rover", "agent_id": "other"},
        raw,
    )
    spoofed = await http_client.post("/mcp/", headers=mcp_headers, json=mcp_body)
    assert spoofed.status_code == 403

    mcp_headers, mcp_body = _mcp(
        "list_topics",
        {"namespace_id": namespace_id},
        raw,
    )
    listed = await http_client.post("/mcp/", headers=mcp_headers, json=mcp_body)
    assert listed.status_code == 200, listed.text
    assert "rover" in listed.text


async def test_other_tenant_cannot_read_topics(store, tenant, http_client):
    owner = await _insert_key(store, tenant, agent_id=None)
    other_tenant = f"topic_http_{uuid.uuid4().hex[:8]}"
    outsider = await _insert_key(store, other_tenant, agent_id=None)
    headers = {"X-API-Key": owner}
    created_ns = await http_client.post(
        "/namespaces",
        headers=headers,
        json={
            "name": f"wiki-{uuid.uuid4().hex[:8]}",
            "read_policy": "open",
            "write_policy": "open",
            "agents": [],
        },
    )
    assert created_ns.status_code == 201, created_ns.text
    namespace_id = created_ns.json()["namespace_id"]
    created = await http_client.post(
        "/topics",
        headers=headers,
        json={"namespace_id": namespace_id, "slug": "rover"},
    )
    assert created.status_code == 201, created.text

    leaked = await http_client.get(
        "/topics/lookup",
        headers={"X-API-Key": outsider},
        params={"namespace_id": namespace_id, "slug": "rover"},
    )
    assert leaked.status_code == 404
