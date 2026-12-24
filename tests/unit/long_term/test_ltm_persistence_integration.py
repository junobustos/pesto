"""Integration test: MemoryBase with PostgresMemoryStore, add + retrieve."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from pesto_core.embed import LocalEmbedder
from pesto_core.memory_base import MemoryBase
from pesto_core.reference_frame import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest.fixture(scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    import uuid

    return f"integration_{uuid.uuid4().hex[:12]}"


async def test_memory_base_add_and_retrieve_with_store(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    job_rf = ReferenceFrame(entities=["job", "software"], field="work")
    await base.add("I am looking for a new job in software engineering.", job_rf)
    await base.add(
        "I want to learn guitar and play music.",
        ReferenceFrame(entities=["guitar", "music"], field="personal"),
    )
    await base.add("I feel bored at my current job and want a change.", job_rf)
    await base.flush()
    query_rf = {
        "goals": ["find job", "career change"],
        "entities": ["job", "software"],
        "emotional_valence": ["boredom"],
        "temporal_scope": ["future"],
        "field": "work",
    }
    results = await base.retrieve(
        "career and job",
        top_k=2,
        query_reference_frame=query_rf,
    )
    assert len(results) <= 2
    assert all(isinstance(r, str) for r in results)


async def test_memory_base_without_store_still_works():
    base = MemoryBase(embedder=LocalEmbedder())
    await base.add(
        "In-memory only action.",
        ReferenceFrame(entities=["example"], field="personal"),
    )
    await base.flush()
    assert len(base.long_term_memory.graph.nodes()) >= 1


# ---------------------------------------------------------------------------
# LIT-003: Temporal decay integration tests
# Goal: verify that created_at is read correctly from real Postgres rows and
# that temporal decay changes retrieval ordering end-to-end in the store path.
# ---------------------------------------------------------------------------


async def _get_action_ids_for_tenant(store, tenant: str) -> list[int]:
    """Return all action IDs for a tenant, ordered by insertion (ascending id)."""
    async with store._engine.connect() as conn:
        rows = (
            await conn.execute(
                text("SELECT id FROM actions WHERE tenant_id = :t ORDER BY id"),
                {"t": tenant},
            )
        ).fetchall()
    return [r[0] for r in rows]


async def _backdate_action(store, action_id: int, age: timedelta) -> None:
    """Set created_at on an action to now - age via direct SQL."""
    async with store._engine.begin() as conn:
        await conn.execute(
            text("UPDATE actions SET created_at = :ts WHERE id = :id"),
            {"ts": datetime.now(UTC) - age, "id": action_id},
        )


async def test_store_recent_memory_ranks_higher(store, tenant):
    """LIT-003: newer memory outranks an older one with comparable similarity.

    Two semantically similar memories are added. The first is backdated 14 days.
    Retrieval with decay active (default 168h half-life) should rank the newer
    memory first because its decay multiplier is ~1.0 vs ~0.25 for the older one.
    """
    rf_job = ReferenceFrame(
        goals=["find job"], entities=["software", "engineering"], field="work"
    )
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("I am searching for a software engineering job.", rf_job)
    await base.add("I want to find a software engineering position.", rf_job)
    await base.flush()

    ids = await _get_action_ids_for_tenant(store, tenant)
    assert len(ids) == 2
    older_id, newer_id = ids[0], ids[1]
    await _backdate_action(store, older_id, timedelta(days=14))

    query_rf = {
        "goals": ["find job"],
        "entities": ["software", "engineering"],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "work",
    }
    results = await base.retrieve_with_ids(
        "software engineering job", top_k=2, query_reference_frame=query_rf
    )
    assert len(results) == 2
    assert results[0]["id"] == newer_id, (
        "Newer memory should rank first — temporal decay should suppress the older one"
    )
    assert results[1]["id"] == older_id


async def test_store_decay_disabled_does_not_penalize_old_memory(store, tenant):
    """LIT-003: with half_life_hours=None, a 1-year-old memory can still rank first.

    Two memories are added: one about job search (backdated 365 days) and one about
    guitar (stays recent). Query is specifically about job search. With decay active,
    the year-old memory's score collapses to near zero and guitar ranks first. With
    decay disabled, the better-matching job memory should rank first.
    """
    rf_job = ReferenceFrame(
        goals=["find job"], entities=["software", "engineering"], field="work"
    )
    rf_guitar = ReferenceFrame(
        goals=["learn instrument"], entities=["guitar", "music"], field="hobby"
    )
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("I am searching for a software engineering job.", rf_job)
    await base.add("I want to learn guitar and play music.", rf_guitar)
    await base.flush()

    ids = await _get_action_ids_for_tenant(store, tenant)
    assert len(ids) == 2
    older_id = ids[0]
    await _backdate_action(store, older_id, timedelta(days=365))

    query_rf = {
        "goals": ["find job"],
        "entities": ["software", "engineering"],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "work",
    }
    # Go through LongTermMemory directly — MemoryBase.retrieve_with_ids() doesn't
    # yet expose half_life_hours (tracked as a follow-up gap).
    results = await base.long_term_memory.retrieve_with_ids(
        "software engineering job",
        base.embedder,
        top_k=2,
        query_reference_frame=query_rf,
        half_life_hours=None,
    )
    assert results, "the job-search memory should still be retrieved"
    assert results[0]["id"] == older_id, (
        "Better-matching memory should rank first when temporal decay is disabled"
    )
    assert all(row["id"] == older_id for row in results)


async def test_get_action_metadata_returns_timezone_aware_created_at(store, tenant):
    """LIT-003: get_action_metadata() must return a timezone-aware datetime.

    temporal_decay() subtracts created_at from datetime.now(UTC). If created_at
    is naive (no tzinfo), that subtraction raises TypeError. This test pins the
    psycopg3 + SQLAlchemy contract so regressions are caught at the DB boundary.
    """
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("Testing timezone-aware timestamps from Postgres.")
    await base.flush()

    ids = await _get_action_ids_for_tenant(store, tenant)
    assert len(ids) == 1

    meta = await store.get_action_metadata(tenant, ids)
    assert len(meta) == 1

    (
        sal,
        ret_count,
        created_at,
        last_retrieved_at,
        replayed_at,
        _confidence,
        *_rest,
    ) = meta[ids[0]]
    assert isinstance(sal, float)
    assert isinstance(ret_count, int)
    assert last_retrieved_at is None, "fresh memory has no retrieval history"
    assert replayed_at is None, "fresh memory has no dream-replay history"
    assert created_at is not None, "created_at should be set for a freshly added memory"
    assert isinstance(created_at, datetime)
    # naive datetime breaks temporal_decay() subtraction against datetime.now(UTC)
    assert created_at.tzinfo is not None, "created_at must be timezone-aware"


async def test_constraints_domain_persisted_and_linked(store, tenant):
    """constraints values get domain rows, appear in subgraphs, and a shared
    constraint value creates an action link."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    shared = "legacy user-settings service dependency"
    rf_a = ReferenceFrame(
        goals=["ship bulk import"],
        entities=["CSV importer"],
        constraints=[shared, "3-day review cycle"],
        temporal_scope=["present"],
        field="work",
    )
    rf_b = ReferenceFrame(
        goals=["fix settings sync"],
        entities=["settings service"],
        constraints=[shared],
        temporal_scope=["present"],
        field="work",
    )
    await base.add(
        "Bulk import is blocked by the settings rollout.", reference_frame=rf_a
    )
    await base.add("Settings sync depends on the legacy service.", reference_frame=rf_b)
    await base.flush()

    async with store._engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT ac.action_id, ac.value FROM action_constraints ac "
                    "JOIN actions a ON a.id = ac.action_id "
                    "WHERE a.tenant_id = :t ORDER BY ac.id"
                ),
                {"t": tenant},
            )
        ).fetchall()
        action_ids = sorted({r[0] for r in rows})
        link_count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM action_links al "
                    "JOIN actions a ON a.id = al.action_id_1 "
                    "WHERE a.tenant_id = :t"
                ),
                {"t": tenant},
            )
        ).scalar()

    values = [r[1] for r in rows]
    assert values.count(shared) == 2  # one row per action
    assert "3-day review cycle" in values
    assert len(action_ids) == 2
    assert link_count >= 1  # shared constraint value links the two actions

    subgraphs = await store.get_action_subgraphs(tenant, action_ids)
    by_id = {sg["id"]: sg for sg in subgraphs}
    assert shared in by_id[action_ids[0]]["constraints"]
    assert shared in by_id[action_ids[1]]["constraints"]


async def test_text_embedding_stored_and_gist_activation_works(store, tenant):
    """Action text embedding persisted and activate_by_text
    finds the memory by whole-sentence similarity (ADR-013)."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["ship onboarding"], field="work")
    await base.add(
        "The onboarding flow has a hard dependency on the legacy service.",
        reference_frame=rf,
    )
    await base.flush()

    async with store._engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id, text_embedding IS NOT NULL FROM actions "
                    "WHERE tenant_id = :t"
                ),
                {"t": tenant},
            )
        ).fetchone()
    assert row is not None
    action_id, has_embedding = row
    assert has_embedding

    embedder = LocalEmbedder()
    qvec = (await embedder.embed_batch(["what blocks the onboarding work?"]))[0]
    results = await store.activate_by_text(tenant, list(qvec), top_k=3)
    assert [aid for aid, _ in results] == [action_id]
    assert results[0][1] > 0.3  # whole-sentence similarity is meaningful


async def test_agent_scoped_add_does_not_link_to_namespace_rows(store, tenant):
    """Scope invariant: agent-scoped and namespace-scoped memories never
    overlap — link formation must respect the same boundary every read
    query enforces (regression for the missing namespace_id IS NULL guard)."""
    ns = await store.create_namespace(
        tenant, name="scope-test", read_policy="shared", write_policy="agent"
    )
    base = MemoryBase(
        embedder=LocalEmbedder(), store=store, tenant_id=tenant, agent_id="agent-x"
    )
    shared_rf = ReferenceFrame(goals=["ship the importer"], field="work")
    # namespace-scoped memory first
    await base.add(
        "Namespace-scoped: importer work.",
        reference_frame=shared_rf,
        namespace_id=ns["namespace_id"],
    )
    # then an agent-scoped memory sharing the exact goal string
    await base.add("Agent-scoped: importer work.", reference_frame=shared_rf)
    await base.flush()

    async with store._engine.connect() as conn:
        link_count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM action_links al "
                    "JOIN actions a1 ON a1.id = al.action_id_1 "
                    "JOIN actions a2 ON a2.id = al.action_id_2 "
                    "WHERE a1.tenant_id = :t AND "
                    "((a1.namespace_id IS NULL) != (a2.namespace_id IS NULL))"
                ),
                {"t": tenant},
            )
        ).scalar()
    assert link_count == 0, "links must never cross the agent/namespace boundary"
