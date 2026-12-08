"""Epistemic-provenance integration tests (ADR-017): real Postgres round trip.

Validates the acceptance criteria end to end — provenance rides the fast-ack
path onto the actions row, is snapshotted in add_events, resolves to effective
confidence in scoring metadata, sways an engineered near-tie in production
ranking, and is exposed on search results. Skipped if DATABASE_URL unset.
"""

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from pesto_core.long_term.activation_retrieval import (
    retrieve_by_activation_with_ids,
)
from pesto_core.long_term.schema import add_events
from pesto_core.memory_base import MemoryBase, MemoryProvenance
from pesto_core.reference_frame.schemas import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")

AGENT_ID = "default"


class ConstantEmbedder384:
    """Same vector for every text: engineered exact similarity ties, so the
    confidence multiplier is the only ranking signal (mirrors the provenance
    eval variant's construction)."""

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        vec = [0.0] * 384
        vec[0] = 1.0
        return [list(vec) for _ in texts]


def _rf(goal: str) -> ReferenceFrame:
    return ReferenceFrame(
        goals=[goal], entities=[], temporal_scope=["past"], field="work"
    )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    return f"test_provenance_{uuid.uuid4().hex[:8]}"


def _make_base(store, tenant) -> MemoryBase:
    return MemoryBase(
        ConstantEmbedder384(), store=store, tenant_id=tenant, agent_id=AGENT_ID
    )


async def test_provenance_persists_on_action_row_integration(store, tenant):
    """add(provenance=…) → inbox → worker → actions.provenance, verbatim."""
    base = _make_base(store, tenant)
    prov = MemoryProvenance(
        source_type="sensor", source_id="lidar-front", confidence=0.85
    )
    await base.add("the lidar saw a wall", reference_frame=_rf("map"), provenance=prov)
    await base.add("no provenance here", reference_frame=_rf("other"))
    await base.flush()

    ids = await store.list_action_ids(tenant, agent_id=AGENT_ID)
    subgraphs = await store.get_action_subgraphs(tenant, sorted(ids))
    by_text = {sg["action_text"]: sg for sg in subgraphs}
    assert by_text["the lidar saw a wall"]["provenance"] == prov.model_dump()
    assert by_text["no provenance here"]["provenance"] is None


async def test_add_events_snapshots_provenance_integration(store, tenant):
    """The audit row carries the persist-time epistemic snapshot."""
    base = _make_base(store, tenant)
    prov = MemoryProvenance(source_type="told", source_id="user-7", evidence_count=3)
    await base.add(
        "the user said the deploy failed",
        reference_frame=_rf("deploys"),
        provenance=prov,
    )
    await base.flush()

    q = select(add_events.c.provenance).where(add_events.c.tenant_id == tenant)
    async with store._engine.connect() as conn:
        rows = (await conn.execute(q)).fetchall()
    assert [r[0] for r in rows] == [prov.model_dump()]


async def test_metadata_resolves_effective_confidence_integration(store, tenant):
    """get_action_metadata returns the resolved value: explicit scalar wins,
    evidence_count derives n/(n+1), absent provenance is None."""
    base = _make_base(store, tenant)
    await base.add(
        "explicit scalar",
        reference_frame=_rf("a"),
        provenance=MemoryProvenance(confidence=0.3, evidence_count=9),
    )
    await base.add(
        "counts only",
        reference_frame=_rf("b"),
        provenance=MemoryProvenance(evidence_count=4),
    )
    await base.add("no claim", reference_frame=_rf("c"))
    await base.flush()

    ids = await store.list_action_ids(tenant, agent_id=AGENT_ID)
    meta = await store.get_action_metadata(tenant, ids)
    subgraphs = await store.get_action_subgraphs(tenant, ids)
    conf_by_text = {sg["action_text"]: meta[sg["id"]][5] for sg in subgraphs}
    assert conf_by_text["explicit scalar"] == pytest.approx(0.3)
    assert conf_by_text["counts only"] == pytest.approx(0.8)
    assert conf_by_text["no claim"] is None


async def test_confidence_sways_production_ranking_integration(store, tenant):
    """Engineered near-tie through the real pipeline: identical RFs and a
    constant embedder make similarity/salience/links equal; the intended
    winner is seeded SECOND (the id tie-break favours first), so only c_mult
    can put it on top."""
    base = _make_base(store, tenant)
    await base.add("the flaky prototype claim", reference_frame=_rf("door status"))
    await base.add(
        "the corroborated observation",
        reference_frame=_rf("door status"),
        provenance=MemoryProvenance(source_type="observed", evidence_count=9),
    )
    await base.flush()

    results = await retrieve_by_activation_with_ids(
        store,
        tenant,
        _rf("door status").to_dict(),
        ConstantEmbedder384(),
        top_k=2,
        agent_id=AGENT_ID,
    )
    assert [r["text"] for r in results] == [
        "the corroborated observation",
        "the flaky prototype claim",
    ]
    # Search surface exposes the epistemic fields (resolved confidence).
    top = results[0]
    assert top["source_type"] == "observed"
    assert top["confidence"] == pytest.approx(0.9)
    assert top["evidence_count"] == 9
    assert top["verified"] is False
    assert results[1]["source_type"] is None
    assert results[1]["confidence"] is None


async def test_consolidation_candidates_carry_no_confidence_integration(store, tenant):
    """ADR-017 as amended (PR #73 review): provenance affects surfacing only.
    The dormancy sweep's candidate rows expose no confidence channel — a
    doubted memory is exactly as durable as a neutral one."""
    base = _make_base(store, tenant)
    await base.add(
        "doubted memory",
        reference_frame=_rf("sweep"),
        provenance=MemoryProvenance(confidence=0.2),
    )
    await base.flush()

    rows = await store.get_consolidation_candidates(tenant, agent_id=AGENT_ID)
    assert len(rows) == 1
    # (id, salience, retrieval_count, created_at, last_retrieved_at,
    #  replayed_at, is_derived)
    assert len(rows[0]) == 7
    # Still no confidence element: a caller-asserted 0.2 confidence must not
    # reach the sweep (ADR-017 as amended). The one added field is is_derived,
    # a fact about how the row was created — and this row is a direct add.
    assert rows[0][6] is False
