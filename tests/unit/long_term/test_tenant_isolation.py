"""Integration tests proving cross-tenant memory leakage is impossible.

Skipped when DATABASE_URL / PESTO_DATABASE_URL is unset.

Audit summary
-------------
Every SQL query in PostgresMemoryStore that touches tenant data was reviewed:

  add_memory          — inserts into actions with tenant_id; domain-table joins filter
                        via `a.c.tenant_id == tenant_id`; link query via same alias
  delete_memory       — WHERE actions.c.tenant_id == tenant_id
  delete_all_memories — WHERE actions.c.tenant_id == tenant_id
  activate_by_domain  — WHERE a.c.tenant_id == tenant_id (via join alias)
  filter_by_field     — WHERE actions.c.tenant_id == tenant_id
  list_action_ids     — WHERE actions.c.tenant_id == tenant_id
  get_linked_action_ids  — WHERE a1.tenant_id == tenant_id AND a2.tenant_id == tenant_id
  get_action_subgraphs   — WHERE actions.c.tenant_id == tenant_id
  get_action_metadata    — WHERE actions.c.tenant_id == tenant_id
  record_retrievals      — WHERE actions.c.tenant_id == tenant_id

Domain tables (goals, entities, emotional_valence, temporal_scope) have no direct
tenant_id column; they're always accessed via a JOIN to actions filtered by tenant_id.
This is intentional and safe — a domain row cannot be reached without routing through
the actions table.

api_keys and usage_logs: filtered by key_hash / api_key_id respectively; not tenant
data in the cross-contamination sense.
"""

import os
import uuid

import pytest
import pytest_asyncio

from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")

_DUMMY_VEC = [0.1] * 384
_DUMMY_VEC2 = [0.9] * 384


def _make_memory(text: str, goal: str, field: str = "test") -> tuple[Memory, dict]:
    memory = Memory(
        action=text,
        reference_frame=ReferenceFrame(
            goals=[goal],
            entities=["isolation-test"],
            emotional_valence=["neutral"],
            temporal_scope=["present"],
            field=field,
        ),
    )
    embeddings = {
        "goals": [(goal, _DUMMY_VEC)],
        "entities": [("isolation-test", _DUMMY_VEC)],
        "emotional_valence": [("neutral", _DUMMY_VEC)],
        "temporal_scope": [("present", _DUMMY_VEC)],
    }
    return memory, embeddings


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant_a():
    return f"isolation_a_{uuid.uuid4().hex[:8]}"


@pytest.fixture
def tenant_b():
    return f"isolation_b_{uuid.uuid4().hex[:8]}"


async def test_activate_by_domain_cross_tenant(store, tenant_a, tenant_b):
    """activate_by_domain must not return rows from another tenant."""
    mem_a, emb_a = _make_memory("secret project alpha", "find alpha")
    mem_b, emb_b = _make_memory("secret project beta", "find alpha")  # same goal value

    await store.add_memory(tenant_a, "agent", mem_a, emb_a)
    await store.add_memory(tenant_b, "agent", mem_b, emb_b)

    ids_a = await store.activate_by_domain(tenant_a, "goals", _DUMMY_VEC)
    ids_b = await store.activate_by_domain(tenant_b, "goals", _DUMMY_VEC)

    action_ids_a = {r[0] for r in ids_a}
    action_ids_b = {r[0] for r in ids_b}

    assert action_ids_a.isdisjoint(action_ids_b), (
        "activate_by_domain returned overlapping action_ids across tenants"
    )


async def test_filter_by_field_cross_tenant(store, tenant_a, tenant_b):
    """filter_by_field must not return rows from another tenant."""
    shared_field = f"shared_field_{uuid.uuid4().hex[:6]}"
    mem_a, emb_a = _make_memory("tenant A memory", "goal_a", field=shared_field)
    mem_b, emb_b = _make_memory("tenant B memory", "goal_b", field=shared_field)

    await store.add_memory(tenant_a, "agent", mem_a, emb_a)
    await store.add_memory(tenant_b, "agent", mem_b, emb_b)

    ids_a = await store.filter_by_field(tenant_a, shared_field)
    ids_b = await store.filter_by_field(tenant_b, shared_field)

    assert set(ids_a).isdisjoint(set(ids_b)), (
        "filter_by_field returned overlapping action_ids across tenants"
    )


async def test_get_action_subgraphs_cross_tenant(store, tenant_a, tenant_b):
    """get_action_subgraphs must not return another tenant's action text."""
    mem_a, emb_a = _make_memory("alpha secret text", "goal_a")
    mem_b, emb_b = _make_memory("beta secret text", "goal_b")

    await store.add_memory(tenant_a, "agent", mem_a, emb_a)
    await store.add_memory(tenant_b, "agent", mem_b, emb_b)

    ids_a = await store.list_action_ids(tenant_a)
    ids_b = await store.list_action_ids(tenant_b)

    # Attempt to read tenant_b's action_ids as tenant_a
    subgraphs = await store.get_action_subgraphs(tenant_a, ids_b)
    assert subgraphs == [], (
        "get_action_subgraphs returned tenant_b's data when called as tenant_a"
    )

    # And vice versa
    subgraphs = await store.get_action_subgraphs(tenant_b, ids_a)
    assert subgraphs == [], (
        "get_action_subgraphs returned tenant_a's data when called as tenant_b"
    )


async def test_get_action_metadata_cross_tenant(store, tenant_a, tenant_b):
    """get_action_metadata must return empty dict for another tenant's IDs."""
    mem_a, emb_a = _make_memory("metadata alpha", "goal_a")
    await store.add_memory(tenant_a, "agent", mem_a, emb_a)

    ids_a = await store.list_action_ids(tenant_a)

    # Tenant B tries to read tenant A's metadata
    result = await store.get_action_metadata(tenant_b, ids_a)
    assert result == {}, "get_action_metadata leaked tenant_a metadata to tenant_b"


async def test_list_action_ids_isolation(store, tenant_a, tenant_b):
    """list_action_ids returns disjoint sets for different tenants."""
    mem_a, emb_a = _make_memory("list alpha", "goal_a")
    mem_b, emb_b = _make_memory("list beta", "goal_b")

    await store.add_memory(tenant_a, "agent", mem_a, emb_a)
    await store.add_memory(tenant_b, "agent", mem_b, emb_b)

    ids_a = set(await store.list_action_ids(tenant_a))
    ids_b = set(await store.list_action_ids(tenant_b))

    assert ids_a.isdisjoint(ids_b), (
        "list_action_ids returned overlapping IDs across tenants"
    )


async def test_delete_memory_cross_tenant(store, tenant_a, tenant_b):
    """delete_memory with wrong tenant_id must not delete the target row."""
    mem_a, emb_a = _make_memory("do not delete me", "goal_a")
    await store.add_memory(tenant_a, "agent", mem_a, emb_a)

    ids_a = await store.list_action_ids(tenant_a)
    assert ids_a, "setup failed: no action seeded for tenant_a"
    target_id = ids_a[-1]

    # Tenant B attempts to delete tenant A's memory
    await store.delete_memory(tenant_b, target_id)

    # Row must still exist for tenant_a
    remaining = await store.list_action_ids(tenant_a)
    assert target_id in remaining, (
        "delete_memory with wrong tenant_id deleted another tenant's row"
    )
