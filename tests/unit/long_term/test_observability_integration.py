"""Observability store layer: delete_namespace, log_query, get_memory_trace,
list_queries — integration tests (skip if no DATABASE_URL)."""

import os
import uuid

import pytest
import pytest_asyncio

from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    return f"test_obs_{uuid.uuid4().hex[:8]}"


def _memory(text: str, goal: str) -> Memory:
    return Memory(
        action=text,
        reference_frame=ReferenceFrame(
            goals=[goal],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )


async def _add_and_get_id(store, tenant, agent, text, goal) -> int:
    vec = [0.25] * 384
    await store.add_memory(tenant, agent, _memory(text, goal), {"goals": [(goal, vec)]})
    rows = await store.list_recent_actions(tenant, agent_id=agent)
    return next(r[0] for r in rows if r[1] == text)


# -- delete_namespace --------------------------------------------------------


async def test_delete_namespace_orphans_memories_integration(store, tenant):
    """Deleting a namespace removes it but keeps its memories, orphaned to
    agent scope (namespace_id -> NULL). Pass: namespace gone, the memory is
    now visible as an agent-scoped memory and absent from the namespace."""
    ns = await store.create_namespace(tenant, "doomed-ns", "grant", "grant")
    ns_id = ns["namespace_id"]
    vec = [0.2] * 384
    await store.add_memory(
        tenant,
        "agent-a",
        _memory("Shared memory.", "shared-goal"),
        {"goals": [("shared-goal", vec)]},
        namespace_id=ns_id,
    )

    deleted = await store.delete_namespace(tenant, ns_id)
    assert deleted is True
    assert await store.get_namespace(tenant, ns_id) is None

    agent_rows = await store.list_recent_actions(tenant, agent_id="agent-a")
    assert any(r[1] == "Shared memory." for r in agent_rows)
    assert await store.list_action_ids(tenant, namespace_id=ns_id) == []


async def test_delete_namespace_wrong_tenant_integration(store, tenant):
    """delete_namespace is tenant-scoped: another tenant cannot delete it.
    Pass: returns False and the namespace still exists for its owner."""
    ns = await store.create_namespace(tenant, "owned-ns", "grant", "grant")
    ns_id = ns["namespace_id"]

    deleted = await store.delete_namespace(f"{tenant}_intruder", ns_id)
    assert deleted is False
    assert await store.get_namespace(tenant, ns_id) is not None


# -- log_query / get_memory_trace / list_queries -----------------------------


async def test_log_query_and_get_memory_trace_integration(store, tenant):
    """log_query persists a query plus per-result rows; get_memory_trace then
    surfaces that retrieval against the memory. Pass: the trace lists the
    logged query with its agent, text, reference frame, rank and score."""
    action_id = await _add_and_get_id(
        store, tenant, "tracer", "Memory under trace.", "trace-goal"
    )
    query_rf = {
        "goals": ["why trace"],
        "entities": ["unit-test"],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "work",
    }
    await store.log_query(
        tenant,
        agent_id="tracer",
        namespace_id=None,
        query_text="what is being traced",
        query_rf=query_rf,
        results=[(action_id, 0.87)],
        top_k=5,
    )

    trace = await store.get_memory_trace(tenant, action_id)
    assert trace is not None
    assert trace["id"] == action_id
    assert trace["reference_frame"]["goals"] == ["trace-goal"]
    assert len(trace["retrievals"]) == 1
    retrieval = trace["retrievals"][0]
    assert retrieval["agent_id"] == "tracer"
    assert retrieval["query_text"] == "what is being traced"
    assert retrieval["query_rf"]["entities"] == ["unit-test"]
    assert retrieval["rank"] == 0
    assert retrieval["final_score"] == pytest.approx(0.87)


async def test_get_memory_trace_wrong_tenant_integration(store, tenant):
    """get_memory_trace is tenant-scoped. Pass: None for another tenant's id."""
    action_id = await _add_and_get_id(
        store, tenant, "owner", "Private memory.", "private-goal"
    )
    assert await store.get_memory_trace(f"{tenant}_other", action_id) is None


async def test_get_memory_trace_includes_linked_memories_integration(store, tenant):
    """Memories sharing a domain value are linked via action_links, and the
    trace surfaces that lineage. Pass: get_memory_trace lists the sibling
    memory in linked_memories with its id and text."""
    vec = [0.4] * 384
    shared = "shared-link-goal"
    await store.add_memory(
        tenant,
        "linker",
        _memory("First linked memory.", shared),
        {"goals": [(shared, vec)]},
    )
    await store.add_memory(
        tenant,
        "linker",
        _memory("Second linked memory.", shared),
        {"goals": [(shared, vec)]},
    )
    rows = await store.list_recent_actions(tenant, agent_id="linker")
    by_text = {r[1]: r[0] for r in rows}
    first_id = by_text["First linked memory."]
    second_id = by_text["Second linked memory."]

    trace = await store.get_memory_trace(tenant, first_id)
    assert trace is not None
    assert second_id in {lm["id"] for lm in trace["linked_memories"]}
    assert "Second linked memory." in {lm["text"] for lm in trace["linked_memories"]}


async def test_list_queries_newest_first_integration(store, tenant):
    """list_queries returns the tenant's queries newest-first. Pass: both
    logged queries appear, most recent first, scoped to the tenant."""
    action_id = await _add_and_get_id(
        store, tenant, "asker", "Feed memory.", "feed-goal"
    )
    for text in ["first query", "second query"]:
        await store.log_query(
            tenant,
            agent_id="asker",
            namespace_id=None,
            query_text=text,
            query_rf=None,
            results=[(action_id, 0.5)],
            top_k=3,
        )

    queries = await store.list_queries(tenant, limit=50)
    assert [q["query_text"] for q in queries[:2]] == [
        "second query",
        "first query",
    ]
    assert all(q["agent_id"] == "asker" for q in queries)
    assert all(q["result_count"] == 1 for q in queries)


# -- end-to-end: retrieval writes the query log ------------------------------


async def test_retrieve_by_activation_logs_query_integration(store, tenant):
    """A real retrieval through retrieve_by_activation, given query_text and
    query_agent_id, records the query. Pass: list_queries shows the query and
    get_memory_trace shows the retrieved memory's retrieval lineage."""
    from pesto_core.embed import LocalEmbedder
    from pesto_core.long_term.activation_retrieval import retrieve_by_activation

    embedder = LocalEmbedder()
    action_text = "the deployment pipeline finished successfully"
    vec = (await embedder.embed_batch([action_text]))[0]
    memory = Memory(
        action=action_text,
        reference_frame=ReferenceFrame(
            goals=[action_text],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    await store.add_memory(tenant, "deployer", memory, {"goals": [(action_text, vec)]})

    query_rf = {
        "goals": [action_text],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    results = await retrieve_by_activation(
        store,
        tenant,
        query_rf,
        embedder,
        top_k=5,
        agent_id="deployer",
        query_text="did the deployment finish",
        query_agent_id="deployer",
    )
    assert action_text in results

    queries = await store.list_queries(tenant, limit=10)
    assert any(q["query_text"] == "did the deployment finish" for q in queries)

    rows = await store.list_recent_actions(tenant, agent_id="deployer")
    action_id = next(r[0] for r in rows if r[1] == action_text)
    trace = await store.get_memory_trace(tenant, action_id)
    assert trace is not None
    assert any(
        r["query_text"] == "did the deployment finish" for r in trace["retrievals"]
    )
