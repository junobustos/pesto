"""Namespace store methods: structural + integration tests (skip if no DATABASE_URL)."""

import os
import uuid

import pytest
import pytest_asyncio

from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame
from tests.store_backend import STORE_BACKENDS, open_test_store

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


# ---------------------------------------------------------------------------
# Structural (no DB needed)
# ---------------------------------------------------------------------------


def test_postgres_store_has_namespace_methods():
    """PostgresMemoryStore must expose namespace and grant management methods."""
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    expected = (
        "create_namespace",
        "create_namespace_with_agents",
        "grant_agent",
        "get_namespace",
        "get_namespace_access",
        "list_namespaces",
        "list_namespace_agents",
        "remove_namespace_agent",
    )
    for method in expected:
        attr = getattr(PostgresMemoryStore, method, None)
        assert callable(attr), f"PostgresMemoryStore.{method} is not callable"
    from pesto_core.long_term.sqlite_store import SqliteMemoryStore

    for method in expected:
        attr = getattr(SqliteMemoryStore, method, None)
        assert callable(attr), f"SqliteMemoryStore.{method} is not callable"


# ---------------------------------------------------------------------------
# Integration fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture(scope="module", loop_scope="module", params=STORE_BACKENDS)
async def store(request, tmp_path_factory):
    store = await open_test_store(request.param, tmp_path_factory.mktemp("store"))
    try:
        yield store
    finally:
        await store.close()


@pytest.fixture
def tenant():
    return f"test_ns_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# create_namespace
# ---------------------------------------------------------------------------


async def test_create_namespace_returns_dict(store, tenant):
    result = await store.create_namespace(tenant, "my-ns", "grant", "grant")
    assert isinstance(result, dict)
    assert "namespace_id" in result
    assert result["name"] == "my-ns"
    assert result["read_policy"] == "grant"
    assert result["write_policy"] == "grant"
    assert "created_at" in result


async def test_create_namespace_id_is_valid_uuid(store, tenant):
    result = await store.create_namespace(tenant, "uuid-ns", "grant", "grant")
    parsed = uuid.UUID(result["namespace_id"])
    assert str(parsed) == result["namespace_id"]


async def test_create_namespace_unique_per_tenant(store, tenant):
    await store.create_namespace(tenant, "dup-ns", "grant", "grant")
    with pytest.raises(Exception):
        await store.create_namespace(tenant, "dup-ns", "grant", "grant")


async def test_create_namespace_same_name_different_tenants(store, tenant):
    other = f"{tenant}_other"
    r1 = await store.create_namespace(tenant, "shared-name", "grant", "grant")
    r2 = await store.create_namespace(other, "shared-name", "grant", "grant")
    assert r1["namespace_id"] != r2["namespace_id"]


# ---------------------------------------------------------------------------
# grant_agent
# ---------------------------------------------------------------------------


async def test_grant_agent_returns_dict(store, tenant):
    ns = await store.create_namespace(tenant, "grant-ns", "grant", "grant")
    result = await store.grant_agent(ns["namespace_id"], "agent-a", True, False)
    assert isinstance(result, dict)
    assert result["namespace_id"] == ns["namespace_id"]
    assert result["agent_id"] == "agent-a"
    assert result["can_read"] is True
    assert result["can_write"] is False


async def test_grant_agent_write_access(store, tenant):
    ns = await store.create_namespace(tenant, "write-ns", "grant", "grant")
    result = await store.grant_agent(ns["namespace_id"], "writer", True, True)
    assert result["can_write"] is True


# ---------------------------------------------------------------------------
# get_namespace
# ---------------------------------------------------------------------------


async def test_get_namespace_found(store, tenant):
    ns = await store.create_namespace(tenant, "get-ns", "grant", "open")
    result = await store.get_namespace(tenant, ns["namespace_id"])
    assert result is not None
    assert result["namespace_id"] == ns["namespace_id"]
    assert result["name"] == "get-ns"
    assert result["write_policy"] == "open"


async def test_get_namespace_wrong_tenant_returns_none(store, tenant):
    ns = await store.create_namespace(tenant, "iso-ns", "grant", "grant")
    result = await store.get_namespace("entirely-other-tenant", ns["namespace_id"])
    assert result is None


async def test_get_namespace_unknown_id_returns_none(store, tenant):
    result = await store.get_namespace(tenant, str(uuid.uuid4()))
    assert result is None


# ---------------------------------------------------------------------------
# get_namespace_access
# ---------------------------------------------------------------------------


async def test_get_namespace_access_member_flags_integration(store, tenant):
    ns = await store.create_namespace(tenant, "acl-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "reader", True, False)

    access = await store.get_namespace_access(tenant, ns["namespace_id"], "reader")
    assert access == {
        "read_policy": "grant",
        "write_policy": "grant",
        "is_member": True,
        "can_read": True,
        "can_write": False,
    }


async def test_get_namespace_access_non_member_integration(store, tenant):
    ns = await store.create_namespace(tenant, "acl-nm-ns", "open", "grant")
    access = await store.get_namespace_access(tenant, ns["namespace_id"], "stranger")
    assert access == {
        "read_policy": "open",
        "write_policy": "grant",
        "is_member": False,
        "can_read": False,
        "can_write": False,
    }


async def test_get_namespace_access_wrong_tenant_returns_none_integration(
    store, tenant
):
    ns = await store.create_namespace(tenant, "acl-iso-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "a", True, True)
    access = await store.get_namespace_access(
        "entirely-other-tenant", ns["namespace_id"], "a"
    )
    assert access is None


async def test_get_namespace_access_unknown_namespace_returns_none_integration(
    store, tenant
):
    access = await store.get_namespace_access(tenant, str(uuid.uuid4()), "a")
    assert access is None


async def test_get_namespace_access_other_agents_grant_not_leaked_integration(
    store, tenant
):
    """Agent B's grant must not grant agent A anything (JOIN is per-agent)."""
    ns = await store.create_namespace(tenant, "acl-peer-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "agent-b", True, True)
    access = await store.get_namespace_access(tenant, ns["namespace_id"], "agent-a")
    assert access is not None
    assert access["is_member"] is False
    assert access["can_read"] is False
    assert access["can_write"] is False


# ---------------------------------------------------------------------------
# Spreading activation — namespace-scoped queries
# ---------------------------------------------------------------------------


async def test_activate_by_domain_namespace_scoped(store, tenant):
    """Memories written with namespace_id are retrievable via namespace_id."""
    ns = await store.create_namespace(
        tenant, f"act-ns-{uuid.uuid4().hex[:4]}", "grant", "grant"
    )
    vec = [0.5] * 384
    memory = Memory(
        action="Shared namespace memory.",
        reference_frame=ReferenceFrame(
            goals=["namespace-goal"],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    await store.add_memory(
        tenant,
        "agent-a",
        memory,
        {"goals": [("namespace-goal", vec)]},
        namespace_id=ns["namespace_id"],
    )

    results = await store.activate_by_domain(
        tenant, "goals", vec, top_k=5, namespace_id=ns["namespace_id"]
    )
    assert len(results) >= 1
    action_id, score = results[0]
    assert isinstance(action_id, int)
    assert 0 <= score <= 1


async def test_namespace_memory_not_visible_in_agent_scope(store, tenant):
    """Memories written into a namespace do NOT appear in agent-scoped queries."""
    ns = await store.create_namespace(
        tenant, f"scope-ns-{uuid.uuid4().hex[:4]}", "grant", "grant"
    )
    vec = [0.9] * 384
    memory = Memory(
        action="Exclusively namespace-scoped.",
        reference_frame=ReferenceFrame(
            goals=["exclusive-ns-goal"],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    await store.add_memory(
        tenant,
        "agent-a",
        memory,
        {"goals": [("exclusive-ns-goal", vec)]},
        namespace_id=ns["namespace_id"],
    )

    ns_results = await store.activate_by_domain(
        tenant, "goals", vec, top_k=5, namespace_id=ns["namespace_id"]
    )
    agent_results = await store.activate_by_domain(
        tenant, "goals", vec, top_k=50, agent_id="agent-a"
    )

    assert len(ns_results) >= 1
    ns_ids = {aid for aid, _ in ns_results}
    agent_ids = {aid for aid, _ in agent_results}
    assert ns_ids.isdisjoint(agent_ids), (
        "Namespace-scoped memory leaked into agent-scoped query"
    )


async def test_agent_b_can_query_agent_a_namespace_memory(store, tenant):
    """agent_b querying by namespace_id finds memory written by agent_a."""
    ns = await store.create_namespace(
        tenant, f"shared-ns-{uuid.uuid4().hex[:4]}", "grant", "grant"
    )
    await store.grant_agent(ns["namespace_id"], "agent-a", True, True)
    await store.grant_agent(ns["namespace_id"], "agent-b", True, False)

    vec = [0.7] * 384
    memory = Memory(
        action="Written by agent_a into shared namespace.",
        reference_frame=ReferenceFrame(
            goals=["cross-agent-goal"],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    await store.add_memory(
        tenant,
        "agent-a",
        memory,
        {"goals": [("cross-agent-goal", vec)]},
        namespace_id=ns["namespace_id"],
    )

    # agent_b queries via namespace — should find agent_a's memory
    results = await store.activate_by_domain(
        tenant, "goals", vec, top_k=5, namespace_id=ns["namespace_id"]
    )
    assert len(results) >= 1


async def test_get_action_subgraphs_includes_agent_id(store, tenant):
    """Subgraphs returned for namespace memories include agent_id for provenance."""
    ns = await store.create_namespace(
        tenant, f"prov-ns-{uuid.uuid4().hex[:4]}", "grant", "grant"
    )
    vec = [0.3] * 384
    memory = Memory(
        action="Provenance check memory.",
        reference_frame=ReferenceFrame(
            goals=["prov-goal"],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    await store.add_memory(
        tenant,
        "provenance-agent",
        memory,
        {"goals": [("prov-goal", vec)]},
        namespace_id=ns["namespace_id"],
    )

    action_ids = await store.list_action_ids(tenant, namespace_id=ns["namespace_id"])
    assert len(action_ids) >= 1
    subgraphs = await store.get_action_subgraphs(tenant, action_ids)
    assert len(subgraphs) >= 1
    assert "agent_id" in subgraphs[0]
    assert subgraphs[0]["agent_id"] == "provenance-agent"


async def test_list_action_ids_namespace_scoped(store, tenant):
    """list_action_ids with namespace_id returns only namespace-scoped actions."""
    ns = await store.create_namespace(
        tenant, f"list-ns-{uuid.uuid4().hex[:4]}", "grant", "grant"
    )
    ns_memory = Memory(
        action="NS memory.",
        reference_frame=ReferenceFrame(
            goals=[], entities=[], emotional_valence=[], temporal_scope=[], field="work"
        ),
    )
    agent_memory = Memory(
        action="Agent memory.",
        reference_frame=ReferenceFrame(
            goals=[], entities=[], emotional_valence=[], temporal_scope=[], field="work"
        ),
    )
    await store.add_memory(tenant, "a", ns_memory, {}, namespace_id=ns["namespace_id"])
    await store.add_memory(tenant, "a", agent_memory, {})

    ns_ids = await store.list_action_ids(tenant, namespace_id=ns["namespace_id"])
    agent_ids = await store.list_action_ids(tenant, agent_id="a")

    assert len(ns_ids) >= 1
    assert len(agent_ids) >= 1
    assert set(ns_ids).isdisjoint(set(agent_ids)), (
        "list_action_ids with namespace_id returned agent-scoped actions"
    )


# ---------------------------------------------------------------------------
# retrieve_by_activation — namespace-scoped end-to-end retrieval
# ---------------------------------------------------------------------------


async def test_retrieve_by_activation_namespace_spans_three_agents_integration(
    store, tenant
):
    """Seed memories from 3 agents into one namespace; query by namespace_id;
    verify all 3 agents' memories are candidates in the result set."""
    from pesto_core.embed import LocalEmbedder
    from pesto_core.long_term.activation_retrieval import retrieve_by_activation

    ns = await store.create_namespace(
        tenant, f"retrieval-ns-{uuid.uuid4().hex[:4]}", "open", "open"
    )
    ns_id = ns["namespace_id"]
    embedder = LocalEmbedder()

    # Seed one memory per agent — each with a unique distinguishing goal phrase
    agents_and_actions = [
        ("agent-alpha", "alpha agent completed the weekly report"),
        ("agent-beta", "beta agent reviewed the quarterly budget"),
        ("agent-gamma", "gamma agent prepared the annual summary"),
    ]
    for agent_id, action_text in agents_and_actions:
        vec = (await embedder.embed_batch([action_text]))[0]
        memory = Memory(
            action=action_text,
            reference_frame=ReferenceFrame(
                goals=[action_text],
                entities=[agent_id],
                emotional_valence=[],
                temporal_scope=[],
                field="work",
            ),
        )
        await store.add_memory(
            tenant,
            agent_id,
            memory,
            {"goals": [(action_text, vec)], "entities": [(agent_id, vec)]},
            namespace_id=ns_id,
        )

    # Query by namespace_id — should surface all 3 agents' memories as candidates
    query_rf = {
        "goals": ["agent completed task"],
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
        top_k=10,
        namespace_id=ns_id,
    )

    expected_texts = {action for _, action in agents_and_actions}
    assert len(results) >= 3, f"Expected >=3 results, got {len(results)}: {results}"
    for text in expected_texts:
        assert text in results, (
            f"Expected '{text}' in namespace retrieval results, got: {results}"
        )


# ---------------------------------------------------------------------------
# create_namespace_with_agents (atomic)
# ---------------------------------------------------------------------------


async def test_create_namespace_with_agents_persists_grants(store, tenant):
    result = await store.create_namespace_with_agents(
        tenant, "atomic-ns", "grant", "grant", ["a", "b", "c"]
    )
    assert {a["agent_id"] for a in result["agents"]} == {"a", "b", "c"}
    persisted = await store.list_namespace_agents(tenant, result["namespace_id"])
    assert {a["agent_id"] for a in persisted} == {"a", "b", "c"}
    for agent in persisted:
        assert agent["can_read"] is True
        assert agent["can_write"] is True


async def test_create_namespace_with_agents_empty_list_is_ok(store, tenant):
    result = await store.create_namespace_with_agents(
        tenant, "no-agents", "grant", "grant", []
    )
    assert result["agents"] == []


async def test_create_namespace_with_agents_rolls_back_on_duplicate(store, tenant):
    """Reusing a tenant name raises and leaves no orphaned namespace or grants."""
    await store.create_namespace_with_agents(
        tenant, "rollback-ns", "grant", "grant", ["a"]
    )
    with pytest.raises(Exception):
        await store.create_namespace_with_agents(
            tenant, "rollback-ns", "grant", "grant", ["b", "c"]
        )
    # Only the first namespace exists; the second never persisted any grants.
    nss = await store.list_namespaces(tenant)
    matching = [n for n in nss if n["name"] == "rollback-ns"]
    assert len(matching) == 1
    assert {a["agent_id"] for a in matching[0]["agents"]} == {"a"}


# ---------------------------------------------------------------------------
# list_namespace_agents (tenant-scoped)
# ---------------------------------------------------------------------------


async def test_list_namespace_agents_returns_grants(store, tenant):
    ns = await store.create_namespace(tenant, "list-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "a", True, True)
    await store.grant_agent(ns["namespace_id"], "b", True, False)
    agents = await store.list_namespace_agents(tenant, ns["namespace_id"])
    assert {a["agent_id"] for a in agents} == {"a", "b"}


async def test_list_namespace_agents_wrong_tenant_returns_empty(store, tenant):
    ns = await store.create_namespace(tenant, "scoped-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "a", True, True)
    # Defense in depth: another tenant cannot see grants even with the namespace UUID.
    agents = await store.list_namespace_agents("other-tenant", ns["namespace_id"])
    assert agents == []


# ---------------------------------------------------------------------------
# remove_namespace_agent (tenant-scoped)
# ---------------------------------------------------------------------------


async def test_remove_namespace_agent_removes_row(store, tenant):
    ns = await store.create_namespace(tenant, "rm-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "a", True, True)
    removed = await store.remove_namespace_agent(tenant, ns["namespace_id"], "a")
    assert removed is True
    agents = await store.list_namespace_agents(tenant, ns["namespace_id"])
    assert agents == []


async def test_remove_namespace_agent_missing_returns_false(store, tenant):
    ns = await store.create_namespace(tenant, "miss-ns", "grant", "grant")
    removed = await store.remove_namespace_agent(tenant, ns["namespace_id"], "ghost")
    assert removed is False


async def test_remove_namespace_agent_wrong_tenant_is_noop(store, tenant):
    ns = await store.create_namespace(tenant, "tenant-rm-ns", "grant", "grant")
    await store.grant_agent(ns["namespace_id"], "a", True, True)
    removed = await store.remove_namespace_agent(
        "wrong-tenant", ns["namespace_id"], "a"
    )
    assert removed is False
    # Grant must still exist for the rightful tenant.
    agents = await store.list_namespace_agents(tenant, ns["namespace_id"])
    assert {a["agent_id"] for a in agents} == {"a"}


# ---------------------------------------------------------------------------
# list_namespaces enrichment
# ---------------------------------------------------------------------------


async def test_list_namespaces_includes_agents(store, tenant):
    ns = await store.create_namespace_with_agents(
        tenant, "enriched", "grant", "grant", ["a", "b"]
    )
    nss = await store.list_namespaces(tenant)
    [enriched] = [n for n in nss if n["namespace_id"] == ns["namespace_id"]]
    assert {a["agent_id"] for a in enriched["agents"]} == {"a", "b"}


async def test_list_namespaces_with_no_grants_has_empty_agents(store, tenant):
    ns = await store.create_namespace(tenant, "lonely", "grant", "grant")
    nss = await store.list_namespaces(tenant)
    [lonely] = [n for n in nss if n["namespace_id"] == ns["namespace_id"]]
    assert lonely["agents"] == []
