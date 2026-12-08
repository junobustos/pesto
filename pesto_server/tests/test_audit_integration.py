"""Memory auditability integration tests (LIT-039) — real Postgres.

Proves the five audit questions end to end:

- Q1–Q3 (who retrieved this memory / full history / agent B on which date)
  against the existing ``GET /memories/{id}/trace`` endpoint, including the
  cross-agent shared-namespace case.
- Q4 (creation input + pipeline details) against the new ``add_events`` table:
  one row per persisted memory for every source (MCP add_memory /
  add_memories_batch / add_documents, REST add), carrying session, source,
  RF, salience and action_id.
- Q5 (what did this memory lead the agent to write) by executing the
  documented SQL join — retrieval → subsequent same-session add — directly.
  There is deliberately no endpoint for Q5 (scope decision 2026-07-02).

The LLM is replaced with a deterministic fake (canned RF JSON) so retrieval
matching is exact; embedder, worker, queue and store are all real. Skipped if
DATABASE_URL unset. Requires the current Pesto schema.
"""

import hashlib
import json
import os
import secrets
import uuid

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, select, text

from pesto_core.long_term.schema import add_events, api_keys
from pesto_server.app import create_app

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


class FakeLLM:
    """Deterministic RF generator: same values for adds and queries, so
    domain activation matches exactly without a real model."""

    def __init__(self, topic: str = "shared topic") -> None:
        self._rf = {
            "goals": [topic],
            "entities": [topic],
            "emotional_valence": [],
            "temporal_scope": ["present"],
            "field": "work",
        }

    async def generate(self, prompt: str, *, model: str | None = None) -> str:
        return json.dumps(self._rf)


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
    return f"test_audit_{uuid.uuid4().hex[:8]}"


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
                key_hash=key_hash, tenant_id=tenant, label="audit_test"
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


def _fake_llm(tenant: str, agent_id: str = "default"):
    """Swap the pooled base's LLM for the deterministic fake."""
    from pesto_server.app import get_app_state

    base = get_app_state().pool.get(tenant, agent_id)
    fake = FakeLLM()
    base._llm_client = fake
    base.long_term_memory._llm_client = fake
    return base


async def _mcp(client, raw_key, name, arguments):
    resp = await client.post(
        "/mcp/",
        headers={
            "X-API-Key": raw_key,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert resp.status_code == 200, resp.text
    return resp


async def _add_events_rows(store, tenant) -> list[dict]:
    async with store._engine.connect() as conn:
        rows = (
            await conn.execute(
                select(add_events).where(add_events.c.tenant_id == tenant)
            )
        ).mappings()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Q1–Q3: retrieval lineage via GET /memories/{id}/trace (cross-agent)
# ---------------------------------------------------------------------------


async def test_trace_answers_who_when_and_which_agent(
    store, tenant, api_key_pair, http_client
):
    raw_key, _ = api_key_pair
    ns = await store.create_namespace(tenant, "shared", "open", "open")
    ns_id = ns["namespace_id"]

    writer = _fake_llm(tenant, "agent-a")
    _fake_llm(tenant, "agent-b")

    # Agent A writes into the shared namespace.
    await _mcp(
        http_client,
        raw_key,
        "add_memory",
        {
            "content": "The launch is on Friday.",
            "agent_id": "agent-a",
            "namespace_id": ns_id,
        },
    )
    await writer.flush()

    # Agent B retrieves it from the namespace.
    resp = await _mcp(
        http_client,
        raw_key,
        "search_memory",
        {
            "query": "when is the launch?",
            "agent_id": "agent-b",
            "namespace_id": ns_id,
            "session_id": "sess-b-1",
        },
    )
    assert "The launch is on Friday." in resp.text

    # Attribution (LIT-040): REST search carries the authoring agent; the
    # MCP opt-in prefixes it while the default response stays plain texts.
    resp = await http_client.get(
        "/memories/search",
        headers={"X-API-Key": raw_key},
        params={"query": "launch", "agent_id": "agent-b", "namespace_id": ns_id},
    )
    assert resp.status_code == 200
    [hit] = [r for r in resp.json() if "launch" in r["text"]]
    assert hit["source_agent_id"] == "agent-a"

    resp = await _mcp(
        http_client,
        raw_key,
        "search_memory",
        {
            "query": "when is the launch?",
            "agent_id": "agent-b",
            "namespace_id": ns_id,
            "include_attribution": True,
        },
    )
    assert "[from agent-a] The launch is on Friday." in resp.text

    # Find the memory id, then ask the trace endpoint the three questions.
    [event] = await _add_events_rows(store, tenant)
    action_id = event["action_id"]

    resp = await http_client.get(
        f"/memories/{action_id}/trace", headers={"X-API-Key": raw_key}
    )
    assert resp.status_code == 200
    trace = resp.json()

    retrievals = trace["retrievals"]
    # Three retrievals above (MCP, REST, attributed MCP) — the lineage holds
    # them all; assert the questions against the original MCP search.
    assert len(retrievals) == 3
    # Q1: who called this memory?
    assert {r["agent_id"] for r in retrievals} == {"agent-b"}
    # Q2: history — the query text and rank are part of the lineage.
    launch_queries = [r for r in retrievals if r["query_text"] == "when is the launch?"]
    assert launch_queries and all(r["rank"] == 0 for r in launch_queries)
    # Q3: did agent B use it, and when?
    assert all(r["created_at"] is not None for r in retrievals)


# ---------------------------------------------------------------------------
# Q4: add_events rows for every source
# ---------------------------------------------------------------------------


async def test_add_events_written_for_all_sources(
    store, tenant, api_key_pair, http_client
):
    raw_key, _ = api_key_pair
    from pesto_core.document.decompose import SplitResult
    from pesto_core.reference_frame.schemas import ReferenceFrame

    base = _fake_llm(tenant)

    async def atomic_split(content, parent_rf, parent_gist):
        return SplitResult(ReferenceFrame(field="work"), [])

    base.short_term_memory._splitter = atomic_split

    await _mcp(
        http_client,
        raw_key,
        "add_memory",
        {"content": "single memory", "session_id": "sess-x"},
    )
    await _mcp(
        http_client,
        raw_key,
        "add_memories_batch",
        {"contents": ["batch one", "batch two"], "session_id": "sess-x"},
    )
    await _mcp(
        http_client,
        raw_key,
        "add_documents",
        {"documents": ["A document that stays atomic."], "session_id": "sess-x"},
    )
    resp = await http_client.post(
        "/memories",
        headers={"X-API-Key": raw_key},
        json={"content": "rest memory", "session_id": "sess-x"},
    )
    assert resp.status_code == 202
    await base.flush()

    rows = await _add_events_rows(store, tenant)
    by_source = {}
    for r in rows:
        by_source.setdefault(r["source"], []).append(r)

    assert len(by_source["add_memory"]) == 1
    assert len(by_source["add_memories_batch"]) == 2
    assert len(by_source["add_documents"]) == 1
    assert len(by_source["rest"]) == 1
    for r in rows:
        assert r["session_id"] == "sess-x"
        assert r["action_id"] is not None
        assert r["rf"] is not None
        assert r["salience"] is not None
        assert r["duration_ms"] is not None
    # Document leaves carry the fragment-guard verdict; direct adds don't.
    assert by_source["add_documents"][0]["fragment"] is False
    assert by_source["add_memory"][0]["fragment"] is None


# ---------------------------------------------------------------------------
# Q5: retrieval → subsequent same-session write (the documented SQL join)
# ---------------------------------------------------------------------------

Q5_JOIN = text(
    """
    SELECT ae.action_id, a.action_text, ae.created_at
    FROM retrieval_results rr
    JOIN query_logs ql ON ql.id = rr.query_log_id
    JOIN add_events ae ON ae.tenant_id = ql.tenant_id
        AND ae.agent_id = ql.agent_id
        AND ae.session_id = ql.session_id
        AND ae.created_at >= ql.created_at
    JOIN actions a ON a.id = ae.action_id
    WHERE rr.action_id = :memory_id
      AND ql.tenant_id = :tenant_id
      AND ql.session_id IS NOT NULL
    ORDER BY ae.created_at
    """
)


async def test_q5_join_links_retrieval_to_subsequent_write(
    store, tenant, api_key_pair, http_client
):
    raw_key, _ = api_key_pair
    base = _fake_llm(tenant)

    # The memory whose influence we want to audit.
    await _mcp(
        http_client,
        raw_key,
        "add_memory",
        {"content": "Fact X: the sky is blue.", "session_id": "sess-before"},
    )
    await base.flush()
    [x_event] = await _add_events_rows(store, tenant)
    x_id = x_event["action_id"]

    # Session "sess-cause": retrieve X, then write Y.
    resp = await _mcp(
        http_client,
        raw_key,
        "search_memory",
        {"query": "what color is the sky?", "session_id": "sess-cause"},
    )
    assert "Fact X" in resp.text
    await _mcp(
        http_client,
        raw_key,
        "add_memory",
        {
            "content": "Y: told the user the sky is blue.",
            "session_id": "sess-cause",
        },
    )
    await base.flush()

    async with store._engine.connect() as conn:
        rows = (
            await conn.execute(Q5_JOIN, {"memory_id": x_id, "tenant_id": tenant})
        ).fetchall()

    influenced_texts = [r[1] for r in rows]
    # Y was written after retrieving X in the same session → the join finds it.
    assert "Y: told the user the sky is blue." in influenced_texts
    # X itself was added in a different session → not attributed.
    assert "Fact X: the sky is blue." not in influenced_texts
