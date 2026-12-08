"""Integration test: ADR-015 consolidation store methods + Dreamer round trip
against real Postgres.

#adr-review (2026-07-07) called out that the replay-validation gate, dormancy
exclusion, and demotion round trip were only unit-tested against a fake store,
and asked for the full safety-testing setup to land in Phase 2 (when demotion
actually starts) rather than being deferred to Phase 3. This file is that
testing setup. The Dreamer's LLM and reference-frame generator stay injected
fakes (as in tests/unit/long_term/test_dreamer.py) so no LLM API key is
required — only the store-layer SQL and the orchestration around it are under
test here.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from pesto_core.embed import LocalEmbedder
from pesto_core.long_term.consolidation import DreamConfig, Dreamer
from pesto_core.long_term.consolidation.persist import store_gist
from pesto_core.memory_base import MemoryBase
from pesto_core.memory_base.schemas import Memory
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
    return f"integration_{uuid.uuid4().hex[:12]}"


class _FakeLLM:
    """No API key required — gist text is fixed; relation/query prompts are
    routed by their distinctive prompt endings, same convention as the unit
    tests' FakeLLM."""

    def __init__(self, gist: str = "a consolidated gist about the cluster"):
        self.gist = gist

    async def generate(self, prompt: str, **_kwargs: object) -> str:
        stripped = prompt.rstrip()
        if stripped.endswith("RELATED (YES/NO):"):
            return "NO"
        if stripped.endswith("QUERIES:"):
            return ""
        return self.gist


async def _rf_gen(_text: str) -> ReferenceFrame:
    return ReferenceFrame(goals=["rare shared integration goal"])


async def _backdate(store, action_id: int, age: timedelta) -> None:
    """Rewind a memory's decay basis. decay_basis() is max(created_at,
    last_retrieved_at), so a retrieval during test setup would otherwise keep
    the memory rehearsal-fresh no matter how far created_at is pushed back."""
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE actions SET created_at = :ts, "
                "last_retrieved_at = CASE WHEN last_retrieved_at IS NULL "
                "THEN NULL ELSE :ts END "
                "WHERE id = :id"
            ),
            {"ts": datetime.now(UTC) - age, "id": action_id},
        )


async def test_get_consolidation_candidates_excludes_archived(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["shared integration goal"])
    await base.add("candidate one", rf)
    await base.add("candidate two", rf)
    await base.flush()

    rows = await store.get_consolidation_candidates(tenant, agent_id="default")
    ids = sorted(r[0] for r in rows)
    assert len(ids) == 2

    await store.archive_actions(tenant, [ids[0]])
    rows_after = await store.get_consolidation_candidates(tenant, agent_id="default")
    assert len(rows_after) == 1
    assert rows_after[0][0] == ids[1]


async def test_archive_actions_is_idempotent(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("to archive", ReferenceFrame(goals=["x"]))
    await base.flush()
    rows = await store.get_consolidation_candidates(tenant, agent_id="default")
    action_id = rows[0][0]

    first = await store.archive_actions(tenant, [action_id])
    second = await store.archive_actions(tenant, [action_id])
    assert first == 1
    assert second == 0


async def test_dormancy_excludes_archived_from_activation(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["find a rare integration job"], field="work")
    await base.add("a very specific archived memory about a rare integration job", rf)
    await base.flush()
    rows = await store.get_consolidation_candidates(tenant, agent_id="default")
    action_id = rows[0][0]
    await store.archive_actions(tenant, [action_id])

    results = await base.retrieve(
        "rare integration job",
        top_k=5,
        query_reference_frame={
            "goals": ["find a rare integration job"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        },
    )
    assert "archived" not in " ".join(results)


async def test_add_derivations_idempotent_and_records_run_id(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["x"])
    await base.add("source one", rf)
    await base.add("gist placeholder", rf)
    await base.flush()
    rows = await store.get_consolidation_candidates(tenant, agent_id="default")
    ids = sorted(r[0] for r in rows)
    source_id, derived_id = ids[0], ids[1]
    run_id = str(uuid.uuid4())

    first = await store.add_derivations(tenant, derived_id, [source_id], run_id=run_id)
    second = await store.add_derivations(tenant, derived_id, [source_id], run_id=run_id)
    assert first == 1
    assert second == 0

    async with store._engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT run_id FROM memory_derivations "
                    "WHERE derived_id = :d AND source_id = :s"
                ),
                {"d": derived_id, "s": source_id},
            )
        ).fetchone()
    assert row[0] == run_id


async def test_add_link_rejects_cross_tenant_pair(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("mine", ReferenceFrame(goals=["x"]))
    await base.flush()
    rows = await store.get_consolidation_candidates(tenant, agent_id="default")
    mine_id = rows[0][0]

    other_tenant = f"integration_{uuid.uuid4().hex[:12]}"
    other_base = MemoryBase(
        embedder=LocalEmbedder(), store=store, tenant_id=other_tenant
    )
    await other_base.add("not mine", ReferenceFrame(goals=["y"]))
    await other_base.flush()
    other_rows = await store.get_consolidation_candidates(
        other_tenant, agent_id="default"
    )
    other_id = other_rows[0][0]

    inserted = await store.add_link(tenant, mine_id, other_id)
    assert inserted is False


async def test_dream_round_trip_consolidates_and_inherits_links(store, tenant):
    """Weak linked cluster + real query history -> gist persisted, sources
    archived, provenance recorded, external link inherited — end to end
    against real Postgres. The Dreamer's LLM/rf_generator are injected fakes
    (no API key needed); everything else is the real store."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["rare shared integration goal"], field="work")
    await base.add("first weak memory about the rare shared integration goal", rf)
    await base.add("second weak memory about the rare shared integration goal", rf)
    rf_neighbor = ReferenceFrame(
        goals=["rare shared integration goal"], entities=["neighbor entity"]
    )
    await base.add("a still-fresh neighbor memory", rf_neighbor)
    await base.flush()

    ids = sorted(await store.list_action_ids(tenant, agent_id="default"))
    assert len(ids) == 3
    weak_a, weak_b, neighbor_id = ids

    query_rf = {
        "goals": ["rare shared integration goal"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "work",
    }
    await base.retrieve(
        "rare shared integration goal", top_k=2, query_reference_frame=query_rf
    )

    # Push the two weak memories well past the half-life; leave the neighbor
    # fresh so it stays a live, non-candidate neighbor.
    await _backdate(store, weak_a, timedelta(hours=168 * 3))
    await _backdate(store, weak_b, timedelta(hours=168 * 3))

    async def _persist_gist(
        gist_text, rf_out, salience, *, namespace_id, agent_id, provenance=None
    ):
        return await store_gist(
            store,
            LocalEmbedder(),
            tenant,
            Memory(action=gist_text, reference_frame=rf_out, provenance=provenance),
            salience,
            agent_id=agent_id,
            namespace_id=namespace_id,
        )

    dreamer = Dreamer(
        store,
        LocalEmbedder(),
        _FakeLLM(),
        tenant,
        agent_id="default",
        rf_generator=_rf_gen,
        persist_gist=_persist_gist,
        config=DreamConfig(gate_top_k=5, gate_min_pass_ratio=0.1),
    )
    report = await dreamer.dream()

    assert report.gists_created == 1
    assert report.memories_demoted == 2
    assert report.links_inherited == 1

    remaining = set(await store.list_action_ids(tenant, agent_id="default"))
    assert weak_a not in remaining
    assert weak_b not in remaining
    gist_id = next(iter(remaining - {neighbor_id}))

    linked = await store.get_linked_action_ids(tenant, [gist_id], agent_id="default")
    assert neighbor_id in linked[gist_id]

    # Run lifecycle (ADR-016): the pass opened, tracked, and closed its
    # dream_runs row — pending gist recorded before the gate, report on close.
    async with store._engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, pending_gist_ids, report "
                    "FROM dream_runs WHERE run_id = :r"
                ),
                {"r": report.run_id},
            )
        ).fetchone()
    assert row[0] == "completed"
    # pending list is RESOLVED on completion — a completed run with a
    # non-empty pending list would flag this tenant's dream_runs row to
    # list_tenants (and the nightly sweep) forever, even after every memory
    # is gone.
    assert row[1] == []
    assert row[2]["gists_created"] == 1


async def test_demote_cluster_is_atomic_and_rolls_back_on_missing_gist(store, tenant):
    """Zombie-pass protection: if the gist row is gone (the janitor beat a
    presumed-dead pass to it), demotion must not happen. The ownership
    pre-check turns this into a clean (0, 0) refusal — and even if it were
    bypassed, the provenance FK would abort the transaction — either way the
    sources stay live (the governing invariant, enforced by the database)."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["atomicity goal"])
    await base.add("source a", rf)
    await base.add("source b", rf)
    await base.add("the gist stand-in", rf)
    await base.flush()
    ids = sorted(await store.list_action_ids(tenant, agent_id="default"))
    source_a, source_b, gist_id = ids

    assert await store.delete_memory(tenant, gist_id) is True
    archived, links = await store.demote_cluster(
        tenant, gist_id, [source_a, source_b], run_id=str(uuid.uuid4())
    )

    assert (archived, links) == (0, 0)
    live = set(await store.list_action_ids(tenant, agent_id="default"))
    assert source_a in live and source_b in live


async def test_janitor_deletes_orphan_but_keeps_provenanced_gist(store, tenant):
    """A stale run's pending gist without provenance is deleted (its demotion
    never committed); one whose demotion committed is a real memory and stays."""
    from pesto_core.long_term.consolidation import clean_stale_dream_runs

    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["janitor goal"])
    await base.add("a source memory", rf)
    await base.flush()
    (source_id,) = await store.list_action_ids(tenant, agent_id="default")

    async def _gist(text_):
        return await store_gist(
            store,
            LocalEmbedder(),
            tenant,
            Memory(
                action=text_, reference_frame=ReferenceFrame(goals=["janitor goal"])
            ),
            0.5,
            agent_id="default",
            namespace_id=None,
        )

    async def _expire_lease(run_id):
        # Age the run past the lease so the NEXT start_dream_run on this scope
        # is allowed (and expires it), and the janitor sees it as stale.
        async with store._engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE dream_runs SET started_at = now() - interval '3 hours' "
                    "WHERE run_id = :r"
                ),
                {"r": run_id},
            )

    # Run 1: crashed mid-gate — gist pending, no provenance.
    run_orphan = str(uuid.uuid4())
    assert await store.start_dream_run(tenant, run_orphan, agent_id="default")
    orphan_gist = await _gist("orphan gist")
    await store.record_pending_gist(tenant, run_orphan, orphan_gist)
    await _expire_lease(run_orphan)

    # Run 2 (same scope; run 1's stale lease is expired to 'failed' on start):
    # crashed after demotion committed — gist has provenance.
    run_done = str(uuid.uuid4())
    assert await store.start_dream_run(tenant, run_done, agent_id="default")
    kept_gist = await _gist("kept gist")
    await store.record_pending_gist(tenant, run_done, kept_gist)
    await store.demote_cluster(tenant, kept_gist, [source_id], run_id=run_done)
    await _expire_lease(run_done)

    report = await clean_stale_dream_runs(store, tenant, older_than_hours=2.0)

    # run_done was still 'running' (expired now); run_orphan was already
    # 'failed' by run_done's lease takeover — cleaned, not re-expired.
    assert report.runs_expired == 1
    assert report.orphan_gists_deleted == 1
    live = set(await store.list_action_ids(tenant, agent_id="default"))
    assert orphan_gist not in live
    assert kept_gist in live
    assert source_id not in live  # demoted by run 2, untouched by the janitor

    # Cleaned runs carry no pending ids — a second sweep rescans nothing.
    again = await clean_stale_dream_runs(store, tenant, older_than_hours=2.0)
    assert again.runs_expired == 0
    assert again.orphan_gists_deleted == 0


async def test_record_replays_sets_replayed_at_only(store, tenant):
    """Replay refresh is flagged, not disguised as rehearsal: replayed_at is
    set while retrieval_count and last_retrieved_at stay untouched."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("replayed memory", ReferenceFrame(goals=["replay goal"]))
    await base.flush()
    (action_id,) = await store.list_action_ids(tenant, agent_id="default")

    await store.record_replays(tenant, [action_id])

    meta = await store.get_action_metadata(tenant, [action_id])
    (
        _sal,
        retrieval_count,
        _created,
        last_retrieved_at,
        replayed_at,
        _confidence,
        *_rest,
    ) = meta[action_id]
    assert replayed_at is not None
    assert retrieval_count == 0
    assert last_retrieved_at is None


async def test_list_tenants_sees_only_tenants_with_live_memories(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("a memory", ReferenceFrame(goals=["x"]))
    await base.flush()

    tenants_before = await store.list_tenants()
    assert tenant in tenants_before

    (action_id,) = await store.list_action_ids(tenant, agent_id="default")
    await store.archive_actions(tenant, [action_id])
    tenants_after = await store.list_tenants()
    assert tenant not in tenants_after


# --- PR #61 review hardening -------------------------------------------------


async def test_list_tenants_includes_tenant_with_unresolved_runs(store, tenant):
    """A fully-archived tenant with an uncollected dream run must stay visible
    to the sweep — otherwise its stale runs (and pending gists) are never
    janitored."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("a memory", ReferenceFrame(goals=["x"]))
    await base.flush()
    (action_id,) = await store.list_action_ids(tenant, agent_id="default")

    run_id = str(uuid.uuid4())
    assert await store.start_dream_run(tenant, run_id, agent_id="default")
    await store.archive_actions(tenant, [action_id])

    assert tenant in await store.list_tenants()  # running row keeps it visible

    await store.finish_dream_run(tenant, run_id, status="completed", report=None)
    assert tenant not in await store.list_tenants()


async def test_start_dream_run_lease_is_exclusive_per_scope(store, tenant):
    """One running pass per tenant × scope, enforced by the partial unique
    index — a second start on the same scope is refused, other scopes and a
    lease takeover after expiry are allowed."""
    run_a = str(uuid.uuid4())
    assert await store.start_dream_run(tenant, run_a, agent_id="default") is True
    # same scope, lease held → refused
    assert (
        await store.start_dream_run(tenant, str(uuid.uuid4()), agent_id="default")
        is False
    )
    # different scope → its own lease
    assert (
        await store.start_dream_run(tenant, str(uuid.uuid4()), agent_id="other") is True
    )

    # expire run_a's lease; the next start takes over and marks it failed
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE dream_runs SET started_at = now() - interval '3 hours' "
                "WHERE run_id = :r"
            ),
            {"r": run_a},
        )
    run_b = str(uuid.uuid4())
    assert await store.start_dream_run(tenant, run_b, agent_id="default") is True
    async with store._engine.connect() as conn:
        status = (
            await conn.execute(
                text("SELECT status FROM dream_runs WHERE run_id = :r"), {"r": run_a}
            )
        ).scalar()
    assert status == "failed"


async def test_demote_cluster_rehearsal_guard_aborts_all_or_nothing(store, tenant):
    """A source retrieved after the scan snapshot aborts the WHOLE demotion:
    nothing archived, no provenance written, gist row untouched (the caller
    deletes it)."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["guard goal"])
    await base.add("source a", rf)
    await base.add("source b", rf)
    await base.add("gist stand-in", rf)
    await base.flush()
    ids = sorted(await store.list_action_ids(tenant, agent_id="default"))
    source_a, source_b, gist_id = ids

    # Snapshot from the DB clock: record_retrievals stamps last_retrieved_at
    # with now() in Postgres, and the container clock may lag the host's.
    async with store._engine.connect() as conn:
        snapshot = (await conn.execute(text("SELECT now()"))).scalar()
    await store.record_retrievals(tenant, [source_b])  # rehearsed after snapshot

    archived, links = await store.demote_cluster(
        tenant,
        gist_id,
        [source_a, source_b],
        run_id=str(uuid.uuid4()),
        not_retrieved_since=snapshot,
    )

    assert (archived, links) == (0, 0)
    live = set(await store.list_action_ids(tenant, agent_id="default"))
    assert source_a in live and source_b in live
    async with store._engine.connect() as conn:
        n = (
            await conn.execute(
                text("SELECT count(*) FROM memory_derivations WHERE derived_id = :g"),
                {"g": gist_id},
            )
        ).scalar()
    assert n == 0


async def test_agent_scope_links_never_cross_into_namespaces(store, tenant):
    """The namespace-scoping invariant, applied to the link graph: an
    agent-scoped memory sharing a value with a namespace-scoped memory by the
    same agent must neither create nor report a link across the boundary."""
    ns = await store.create_namespace(tenant, "link-scope-ns", "open", "open")
    ns_id = ns["namespace_id"]
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["the exact shared goal value"])
    await base.add("private memory about the exact shared goal value", rf)
    await base.add(
        "shared memory about the exact shared goal value", rf, namespace_id=ns_id
    )
    await base.flush()

    (agent_id_row,) = await store.list_action_ids(tenant, agent_id="default")
    (ns_id_row,) = await store.list_action_ids(tenant, namespace_id=ns_id)

    agent_links = await store.get_linked_action_ids(
        tenant, [agent_id_row], agent_id="default"
    )
    ns_links = await store.get_linked_action_ids(
        tenant, [ns_id_row], namespace_id=ns_id
    )
    assert ns_id_row not in agent_links[agent_id_row]
    assert agent_id_row not in ns_links[ns_id_row]


async def test_archived_endpoints_leave_the_link_graph(store, tenant):
    """Archiving a memory removes it from every neighbor list: a dormant
    neighbor must not dilute the link bonus of survivors or be re-linkable
    by REM."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["dilution goal"])
    await base.add("memory one about the dilution goal", rf)
    await base.add("memory two about the dilution goal", rf)
    await base.flush()
    a, b = sorted(await store.list_action_ids(tenant, agent_id="default"))

    before = await store.get_linked_action_ids(tenant, [a], agent_id="default")
    assert b in before[a]  # linked via the shared goal value

    await store.archive_actions(tenant, [b])
    after = await store.get_linked_action_ids(tenant, [a], agent_id="default")
    assert b not in after[a]


async def test_list_recent_actions_hides_archived_unless_asked(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("stays live", ReferenceFrame(goals=["x"]))
    await base.add("gets archived", ReferenceFrame(goals=["y"]))
    await base.flush()
    rows = await store.list_recent_actions(tenant, agent_id="default")
    archived_id = next(r[0] for r in rows if r[1] == "gets archived")
    await store.archive_actions(tenant, [archived_id])

    default_texts = [
        r[1] for r in await store.list_recent_actions(tenant, agent_id="default")
    ]
    assert default_texts == ["stays live"]

    with_archived = [
        r[1]
        for r in await store.list_recent_actions(
            tenant, agent_id="default", include_archived=True
        )
    ]
    assert sorted(with_archived) == ["gets archived", "stays live"]


async def test_list_agents_excludes_dream_sentinel(store, tenant):
    """The __dream__ sentinel authors namespace gists; it must not surface as
    an agent."""
    from pesto_core.long_term.schema import DREAM_AGENT_SENTINEL

    ns = await store.create_namespace(tenant, "sentinel-ns", "open", "open")
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("a real agent memory", ReferenceFrame(goals=["x"]))
    await base.flush()
    await store_gist(
        store,
        LocalEmbedder(),
        tenant,
        Memory(action="a namespace gist", reference_frame=ReferenceFrame(goals=["x"])),
        0.5,
        agent_id=None,
        namespace_id=ns["namespace_id"],
    )

    agents = await store.list_agents(tenant)
    assert DREAM_AGENT_SENTINEL not in agents
    assert "default" in agents


async def test_delete_memory_if_underived_fences_on_provenance(store, tenant):
    """The janitor's orphan delete is fenced IN SQL: once any demotion commits
    provenance for a gist, the delete must refuse — an unfenced delete would
    CASCADE the memory_derivations rows away and strand archived sources with
    no covering gist (the ADR-015 TOCTOU: a zombie pass committing between the
    janitor's snapshot and its delete)."""
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    await base.add("source one", ReferenceFrame(goals=["fence goal"]))
    await base.add("source two", ReferenceFrame(goals=["fence goal"]))
    await base.flush()
    source_ids = [r[0] for r in await store.list_recent_actions(tenant)]

    covered_gist = await store_gist(
        store,
        LocalEmbedder(),
        tenant,
        Memory(action="covering gist", reference_frame=ReferenceFrame(goals=["g"])),
        0.5,
        agent_id="default",
        namespace_id=None,
    )
    orphan_gist = await store_gist(
        store,
        LocalEmbedder(),
        tenant,
        Memory(action="orphan gist", reference_frame=ReferenceFrame(goals=["g"])),
        0.5,
        agent_id="default",
        namespace_id=None,
    )
    archived, _ = await store.demote_cluster(
        tenant, covered_gist, source_ids, run_id="fence-run", inherit_to=[]
    )
    assert archived == len(source_ids)

    # provenance committed → fenced delete refuses; sources stay covered
    assert await store.delete_memory_if_underived(tenant, covered_gist) is False
    derived = await store.get_run_derived_ids(tenant, "fence-run")
    assert covered_gist in derived

    # no provenance → the true orphan is deleted as before
    assert await store.delete_memory_if_underived(tenant, orphan_gist) is True


# --- LIT-049: the gate ranks against the post-archive world --------------------


def _vec(sim: float, spread_axis: int, *, base_axis: int = 0) -> list[float]:
    """Unit vector with exact cosine `sim` against the base axis; the
    remainder goes to a per-value spread axis so unrelated values stay
    orthogonal."""
    from pesto_core.long_term.schema import EMBEDDING_DIMENSION

    v = [0.0] * EMBEDDING_DIMENSION
    v[base_axis] = sim
    v[spread_axis] = (1.0 - sim * sim) ** 0.5
    return v


class _ScriptedEmbedder:
    """Deterministic embeddings by exact text so the ranking arithmetic is
    controlled to the digit, while activation, links, query logs, and
    demotion all run against real Postgres. Unknown text is a KeyError on
    purpose — a hidden embedding call would silently break the arithmetic."""

    def __init__(self, table: dict[str, list[float]]):
        self.table = table

    async def embed(self, text_: str) -> list[float]:
        return self.table[text_]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.table[t] for t in texts]


async def _linked_gist_gate_scenario(store, tenant, *, gist_goal_sim: float):
    """Weak linked cluster {sources} + fresh competitor, scripted similarities:
    sources 0.90, competitor 0.85, gist `gist_goal_sim` (text channel 0).
    The gist is linked to its sources, as its production add path would link
    it via shared values. Sources are backdated 2 half-lives: dormancy
    candidates (strength ~0.26 < 0.35) whose live link bonus would lend the
    gist +0.1 * mean(0.9 * ~0.267) ~ +0.024 during the gate."""
    table = {
        "the query goal": _vec(1.0, 1),
        "cluster goal": _vec(0.90, 2),
        "competitor goal": _vec(0.85, 3),
        "gist goal": _vec(gist_goal_sim, 4),
        "the query text": _vec(1.0, 6, base_axis=5),
        "source one about the cluster goal": _vec(0.0, 20),
        "source two about the cluster goal": _vec(0.0, 21),
        "a fresh competitor memory": _vec(0.0, 22),
        "a consolidated gist about the cluster": _vec(0.0, 23),
    }
    embedder = _ScriptedEmbedder(table)
    base = MemoryBase(embedder=embedder, store=store, tenant_id=tenant)
    rf_cluster = ReferenceFrame(goals=["cluster goal"])
    await base.add("source one about the cluster goal", rf_cluster)
    await base.add("source two about the cluster goal", rf_cluster)
    await base.add(
        "a fresh competitor memory", ReferenceFrame(goals=["competitor goal"])
    )
    await base.flush()

    ids = sorted(await store.list_action_ids(tenant, agent_id="default"))
    weak_a, weak_b, competitor = ids

    # Real query history: both sources answered this query (top-2 at full
    # strength), so the gate replays it. The retrieval also rehearses them
    # (rc=1) — exactly the state a production cluster is demoted from.
    await base.retrieve(
        "the query text",
        top_k=2,
        query_reference_frame={
            "goals": ["the query goal"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "",
        },
    )
    await _backdate(store, weak_a, timedelta(hours=336))
    await _backdate(store, weak_b, timedelta(hours=336))

    async def _rf_gen_gist(_text: str) -> ReferenceFrame:
        return ReferenceFrame(goals=["gist goal"])

    async def _persist_gist(
        gist_text, rf_out, salience, *, namespace_id, agent_id, provenance=None
    ):
        gist_id = await store_gist(
            store,
            embedder,
            tenant,
            Memory(action=gist_text, reference_frame=rf_out, provenance=provenance),
            salience,
            agent_id=agent_id,
            namespace_id=namespace_id,
        )
        # The production add path links a gist to memories sharing its
        # values; the scripted RF keeps its own value string so the
        # similarity stays controlled — wire the links it would have gotten.
        await store.add_link(tenant, gist_id, weak_a)
        await store.add_link(tenant, gist_id, weak_b)
        return gist_id

    dreamer = Dreamer(
        store,
        embedder,
        _FakeLLM(),
        tenant,
        agent_id="default",
        rf_generator=_rf_gen_gist,
        persist_gist=_persist_gist,
        config=DreamConfig(gate_top_k=1),
    )
    return dreamer, (weak_a, weak_b, competitor)


async def test_gate_rejects_link_boosted_gist_end_to_end(store, tenant):
    """LIT-049 on real Postgres: on its own merits the gist (0.84) ranks below
    the competitor (0.85); only the spreading-activation bonus from its
    still-live sources lifts it past (~0.864). That boost dies with the
    demotion the gate is deciding, so the gate must rank with the sources
    excluded — and reject this cluster."""
    dreamer, (weak_a, weak_b, competitor) = await _linked_gist_gate_scenario(
        store, tenant, gist_goal_sim=0.84
    )

    report = await dreamer.dream()

    assert report.gists_created == 0
    assert report.clusters_rejected_by_gate == 1
    assert report.memories_demoted == 0
    live = set(await store.list_action_ids(tenant, agent_id="default"))
    # sources retained, rejected gist deleted
    assert live == {weak_a, weak_b, competitor}


async def test_gate_passes_own_merit_gist_end_to_end(store, tenant):
    """Counterpart guard: a gist that outranks the competitor with zero help
    from its sources (0.86 > 0.85, no pool slots, no link bonus) is exactly
    the covering summary the gate exists to validate — the cluster demotes."""
    dreamer, (weak_a, weak_b, competitor) = await _linked_gist_gate_scenario(
        store, tenant, gist_goal_sim=0.86
    )

    report = await dreamer.dream()

    assert report.gists_created == 1
    assert report.memories_demoted == 2
    live = set(await store.list_action_ids(tenant, agent_id="default"))
    assert competitor in live
    assert weak_a not in live and weak_b not in live


async def test_rank_candidates_exclusion_matches_real_archival(store, tenant):
    """The exclusion IS the post-archive world: ranking with
    exclude_action_ids={x} before archiving must equal ranking without it
    after x is really archived — same ids, same order, same scores (modulo
    seconds of decay drift between the two calls)."""
    from pesto_core.long_term.activation_retrieval import rank_candidates

    table = {
        "equiv query goal": _vec(1.0, 1),
        "equiv shared goal": _vec(0.9, 2),
        "equiv other goal": _vec(0.7, 3),
        "equiv query text": _vec(1.0, 6, base_axis=5),
        "equiv memory alpha": _vec(0.6, 40, base_axis=5),
        "equiv memory beta": _vec(0.5, 41, base_axis=5),
        "equiv memory gamma": _vec(0.4, 42, base_axis=5),
    }
    embedder = _ScriptedEmbedder(table)
    base = MemoryBase(embedder=embedder, store=store, tenant_id=tenant)
    rf_shared = ReferenceFrame(goals=["equiv shared goal"])
    await base.add("equiv memory alpha", rf_shared)
    await base.add("equiv memory beta", rf_shared)  # links alpha—beta
    await base.add("equiv memory gamma", ReferenceFrame(goals=["equiv other goal"]))
    await base.flush()

    ids = sorted(await store.list_action_ids(tenant, agent_id="default"))
    alpha, _beta, _gamma = ids
    query_rf = {
        "goals": ["equiv query goal"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }

    excluded = await rank_candidates(
        store,
        tenant,
        query_rf,
        embedder,
        top_k=5,
        agent_id="default",
        query_text="equiv query text",
        exclude_action_ids={alpha},
    )
    assert alpha not in [aid for aid, _ in excluded]

    await store.archive_actions(tenant, [alpha])
    archived = await rank_candidates(
        store,
        tenant,
        query_rf,
        embedder,
        top_k=5,
        agent_id="default",
        query_text="equiv query text",
    )

    assert [aid for aid, _ in excluded] == [aid for aid, _ in archived]
    for (_, s_ex), (_, s_ar) in zip(excluded, archived):
        assert s_ar == pytest.approx(s_ex, rel=1e-4)
