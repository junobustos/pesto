"""Integration tests: value resolution against real Postgres (LIT-043)."""

import os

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


async def _entity_values(store, tenant):
    async with store._engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT ae.value FROM action_entities ae "
                    "JOIN actions a ON a.id = ae.action_id "
                    "WHERE a.tenant_id = :t ORDER BY ae.id"
                ),
                {"t": tenant},
            )
        ).fetchall()
    return [r[0] for r in rows]


async def test_get_nearest_domain_value_scoped(store, tenant):
    base = MemoryBase(
        embedder=LocalEmbedder(), store=store, tenant_id=tenant, agent_id="a1"
    )
    await base.add(
        "Enterprise customers hate slow setup.",
        reference_frame=ReferenceFrame(entities=["enterprise customers"], field="work"),
    )
    await base.flush()

    embedder = LocalEmbedder()
    vec = (await embedder.embed_batch(["enterprise customers"]))[0]
    hit = await store.get_nearest_domain_value(
        tenant, "entities", list(vec), agent_id="a1"
    )
    assert hit is not None
    value, sim = hit
    assert value == "enterprise customers"
    assert sim > 0.99

    # different agent scope: no rows visible
    miss = await store.get_nearest_domain_value(
        tenant, "entities", list(vec), agent_id="other-agent"
    )
    assert miss is None


async def test_paraphrase_converges_to_first_seen_and_links(store, tenant):
    """The headline LIT-043 behavior: a later paraphrase adopts the stored
    spelling AND the exact-string link fires."""
    base = MemoryBase(
        embedder=LocalEmbedder(), store=store, tenant_id=tenant, agent_id="a1"
    )
    await base.add(
        "Customers keep asking about onboarding.",
        reference_frame=ReferenceFrame(entities=["the customers"], field="work"),
    )
    await base.flush()
    await base.add(
        "Spoke with more customers today.",
        reference_frame=ReferenceFrame(entities=["customers"], field="work"),
    )
    await base.flush()

    values = await _entity_values(store, tenant)
    # canon is first-seen: both rows carry the first spelling
    assert len(values) == 2
    assert values[0] == values[1] == "the customers"

    async with store._engine.connect() as conn:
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
    assert link_count == 1  # snapped string made the exact-match link fire


async def test_scopes_do_not_cross_resolve(store, tenant):
    """Agent-scoped and namespace-scoped memories are separate dictionaries."""
    ns = await store.create_namespace(
        tenant, name="res-scope", read_policy="shared", write_policy="agent"
    )
    base = MemoryBase(
        embedder=LocalEmbedder(), store=store, tenant_id=tenant, agent_id="a1"
    )
    await base.add(
        "Namespace memory about customers.",
        reference_frame=ReferenceFrame(entities=["the customers"], field="work"),
        namespace_id=ns["namespace_id"],
    )
    await base.flush()
    await base.add(
        "Private memory about customers.",
        reference_frame=ReferenceFrame(entities=["customers"], field="work"),
    )
    await base.flush()

    values = await _entity_values(store, tenant)
    # no cross-scope snap: each scope keeps its own spelling
    assert sorted(values) == ["customers", "the customers"]
