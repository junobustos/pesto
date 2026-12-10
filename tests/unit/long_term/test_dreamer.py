"""Unit tests for the dream worker (ADR-015 Phase 2).

A fake in-memory store + fake LLM exercise the orchestration without a database
or a live model. The focus is the consolidation invariant — nothing is demoted
until a validated covering gist exists — and the REM link-discovery pass.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pesto_core.long_term.consolidation import DreamConfig, Dreamer
from pesto_core.long_term.consolidation.dreamer import (
    candidate_strength,
    effective_dormancy_threshold,
)
from pesto_core.long_term.salience import resolve_confidence
from pesto_core.reference_frame import ReferenceFrame

NOW = datetime(2026, 7, 6, 12, 0, 0, tzinfo=UTC)
OLD = NOW - timedelta(hours=168 * 3)  # ~3 half-lives → weak


class FakeStore:
    """Minimal MemoryStore stand-in covering the methods Dreamer touches."""

    def __init__(self):
        # id -> dict(text, salience, rc, created, last_ret, archived, agent, ns)
        self.actions: dict[int, dict] = {}
        self.links: set[frozenset[int]] = set()
        self.queries_for: dict[int, list[dict]] = {}
        self.derivations: list[tuple[int, list[int]]] = []
        self.deleted: list[int] = []
        # domain-activation scores used by the replay gate's ranking
        self.activation_scores: dict[int, float] = {}
        # text-channel scores (ADR-013 gist channel) + call log
        self.text_scores: dict[int, float] = {}
        self.text_activation_calls: list[list[float]] = []
        # run_id -> lifecycle row (start/finish/pending gists)
        self.dream_runs: dict[str, dict] = {}
        self.pending_log: list[tuple[str, int]] = []
        # each record_replays() call, sorted
        self.replays: list[list[int]] = []
        # every demote_cluster() call (gist_id + rehearsal-guard timestamp)
        self.demote_calls: list[dict] = []
        # dream supersession inputs; empty means the pass judges nothing
        self.facts: list[dict] = []
        self.relations: list[tuple] = []

    def add(
        self,
        aid,
        text,
        *,
        salience=0.5,
        rc=0,
        created=OLD,
        last_ret=None,
        agent="a1",
        ns=None,
        provenance=None,
    ):
        self.actions[aid] = dict(
            text=text,
            salience=salience,
            rc=rc,
            created=created,
            last_ret=last_ret,
            replayed=None,
            archived=None,
            agent=agent,
            ns=ns,
            provenance=provenance,
        )

    def link(self, a, b):
        self.links.add(frozenset((a, b)))

    def _live_scope(self, agent_id, namespace_id):
        out = []
        for aid, r in self.actions.items():
            if r["archived"] is not None:
                continue
            if namespace_id is not None and r["ns"] != namespace_id:
                continue
            if agent_id is not None and (r["agent"] != agent_id or r["ns"] is not None):
                continue
            out.append(aid)
        return out

    # --- consolidation methods ---
    async def get_consolidation_candidates(
        self, tenant_id, *, agent_id=None, namespace_id=None, limit=500
    ):
        ids = self._live_scope(agent_id, namespace_id)
        # No confidence element: the sweep ranks by usage-only strength
        # (ADR-017 as amended, PR #73 review).
        rows = [
            (
                aid,
                self.actions[aid]["salience"],
                self.actions[aid]["rc"],
                self.actions[aid]["created"],
                self.actions[aid]["last_ret"],
                self.actions[aid]["replayed"],
                # is_derived, resolved exactly as the Postgres query does:
                # a gist the dreamer persisted carries source_type="derived".
                (self.actions[aid].get("provenance") or {}).get("source_type")
                == "derived",
            )
            for aid in ids
        ]
        return rows[:limit]

    async def get_linked_action_ids(
        self, tenant_id, action_ids, *, agent_id=None, namespace_id=None
    ):
        out = {aid: [] for aid in action_ids}
        for pair in self.links:
            a, b = tuple(pair)
            if a in out:
                out[a].append(b)
            if b in out:
                out[b].append(a)
        return out

    async def get_action_subgraphs(self, tenant_id, action_ids):
        return [
            {
                "id": aid,
                "action_text": self.actions[aid]["text"],
                "provenance": self.actions[aid].get("provenance"),
            }
            for aid in action_ids
            if aid in self.actions
        ]

    async def get_queries_for_actions(self, tenant_id, action_ids, *, limit=50):
        seen = []
        for aid in action_ids:
            seen.extend(self.queries_for.get(aid, []))
        return seen[:limit]

    async def archive_actions(self, tenant_id, action_ids, **_extra):
        n = 0
        for aid in action_ids:
            if aid in self.actions and self.actions[aid]["archived"] is None:
                self.actions[aid]["archived"] = NOW
                n += 1
        return n

    async def add_derivations(
        self, tenant_id, derived_id, source_ids, *, kind="consolidation", run_id=None
    ):
        self.derivations.append((derived_id, list(source_ids), run_id))
        return len(source_ids)

    async def demote_cluster(
        self,
        tenant_id,
        gist_id,
        source_ids,
        *,
        run_id=None,
        inherit_to=None,
        kind="consolidation",
        not_retrieved_since=None,
        actor=None,
        reason=None,
    ):
        self.demote_calls.append(dict(gist_id=gist_id, since=not_retrieved_since))
        # All-or-nothing rehearsal guard, mirroring the real store: a source
        # retrieved after the scan snapshot aborts the whole demotion.
        if not_retrieved_since is not None:
            for aid in source_ids:
                last_ret = self.actions.get(aid, {}).get("last_ret")
                if last_ret is not None and last_ret > not_retrieved_since:
                    return 0, 0
        archived = await self.archive_actions(tenant_id, source_ids)
        if archived == 0:
            return 0, 0
        self.derivations.append((gist_id, list(source_ids), run_id))
        links_inherited = 0
        for neighbor_id in inherit_to or []:
            if neighbor_id == gist_id:
                continue
            await self.add_link(tenant_id, gist_id, neighbor_id)
            links_inherited += 1
        return archived, links_inherited

    async def record_replays(self, tenant_id, action_ids):
        for aid in action_ids:
            if aid in self.actions:
                self.actions[aid]["replayed"] = NOW
        self.replays.append(sorted(action_ids))

    async def start_dream_run(
        self, tenant_id, run_id, *, agent_id=None, namespace_id=None, lease_hours=2.0
    ):
        # Per-scope lease, mirroring the real store's partial unique index.
        for row in self.dream_runs.values():
            if (
                row["status"] == "running"
                and row["agent"] == agent_id
                and row["ns"] == namespace_id
            ):
                return False
        self.dream_runs[run_id] = dict(
            tenant=tenant_id,
            agent=agent_id,
            ns=namespace_id,
            status="running",
            pending=[],
            report=None,
        )
        return True

    async def record_pending_gist(self, tenant_id, run_id, gist_id):
        self.dream_runs[run_id]["pending"].append(gist_id)
        # append-only call history — survives clear_pending_gists, so tests
        # can assert "recorded before the gate" after the run resolves it
        self.pending_log.append((run_id, gist_id))

    async def clear_pending_gists(self, tenant_id, run_id):
        self.dream_runs[run_id]["pending"] = []

    async def get_run_derived_ids(self, tenant_id, run_id):
        return {derived for derived, _sources, rid in self.derivations if rid == run_id}

    async def finish_dream_run(self, tenant_id, run_id, *, status, report=None):
        self.dream_runs[run_id]["status"] = status
        self.dream_runs[run_id]["report"] = report

    async def delete_memory(self, tenant_id, action_id):
        self.deleted.append(action_id)
        self.actions.pop(action_id, None)
        return True

    async def list_action_ids(self, tenant_id, *, agent_id=None, namespace_id=None):
        return self._live_scope(agent_id, namespace_id)

    async def list_supersession_facts(
        self, tenant_id, *, agent_id=None, namespace_id=None
    ):
        return list(self.facts)

    async def add_relation(
        self,
        tenant_id,
        from_action_id,
        to_action_id,
        relation_type,
        agent_id,
        **_extra,
    ):
        self.relations.append((from_action_id, to_action_id, relation_type, agent_id))
        return {"created": True}

    async def add_link(self, tenant_id, a, b):
        key = frozenset((a, b))
        if key in self.links:
            return False
        self.links.add(key)
        return True

    # --- methods used by rank_candidates (replay gate) ---
    async def activate_by_text(
        self, tenant_id, qvec, top_k=50, *, agent_id=None, namespace_id=None
    ):
        self.text_activation_calls.append(list(qvec))
        live = set(self._live_scope(agent_id, namespace_id))
        pairs = [(aid, score) for aid, score in self.text_scores.items() if aid in live]
        pairs.sort(key=lambda x: -x[1])
        return pairs[:top_k]

    async def activate_by_domain(
        self,
        tenant_id,
        domain,
        qvec,
        top_k=50,
        *,
        agent_id=None,
        namespace_id=None,
        candidate_action_ids=None,
    ):
        if domain != "goals":
            return []
        live = set(self._live_scope(agent_id, namespace_id))
        pairs = [
            (aid, score) for aid, score in self.activation_scores.items() if aid in live
        ]
        pairs.sort(key=lambda x: -x[1])
        return pairs[:top_k]

    async def get_action_metadata(self, tenant_id, action_ids):
        return {
            aid: (
                self.actions[aid]["salience"],
                self.actions[aid]["rc"],
                NOW,
                None,
                None,
                resolve_confidence(self.actions[aid].get("provenance")),
            )
            for aid in action_ids
            if aid in self.actions
        }


class FakeEmbedder:
    async def embed_batch(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]


class FakeLLM:
    def __init__(self, gist="consolidated gist", relation="NO", synthetic_queries=None):
        self.gist = gist
        self.relation = relation
        self.synthetic_queries = synthetic_queries or []
        self.prompts: list[str] = []

    async def generate(
        self, prompt, *, model=None, temperature=None, response_schema=None
    ):
        # temperature/response_schema mirror the LLMClient protocol extension
        # on claude/rf-determinism so this fake stays merge-compatible.
        self.prompts.append(prompt)
        stripped = prompt.rstrip()
        if stripped.endswith("RELATED (YES/NO):"):
            return self.relation
        if stripped.endswith("QUERIES:"):
            return "\n".join(self.synthetic_queries)
        return self.gist


async def _rf_gen(text):
    return ReferenceFrame(goals=["shared goal"])


def _make_dreamer(store, llm, gist_id=999, config=None):
    async def persist_gist(
        text, rf, salience, *, namespace_id, agent_id, provenance=None
    ):
        store.add(
            gist_id,
            text,
            salience=salience,
            created=NOW,
            agent=agent_id or "a1",
            ns=namespace_id,
            provenance=provenance,
        )
        return gist_id

    return Dreamer(
        store,
        FakeEmbedder(),
        llm,
        "t1",
        agent_id="a1",
        rf_generator=_rf_gen,
        persist_gist=persist_gist,
        config=config or DreamConfig(),
    )


def _weak_cluster_store():
    store = FakeStore()
    store.add(1, "interview prep with recruiter")
    store.add(2, "phone screen with recruiter")
    store.link(1, 2)
    # both memories were retrieved by this query historically
    q = {"query_text": "recruiter", "query_rf": {"goals": ["recruiter"]}}
    store.queries_for[1] = [q]
    store.queries_for[2] = [q]
    return store


async def test_scope_requires_exactly_one():
    store = FakeStore()
    with pytest.raises(ValueError):
        _ = Dreamer(
            store,
            FakeEmbedder(),
            FakeLLM(),
            "t1",
            rf_generator=_rf_gen,
            persist_gist=None,
        )
    with pytest.raises(ValueError):
        _ = Dreamer(
            store,
            FakeEmbedder(),
            FakeLLM(),
            "t1",
            agent_id="a1",
            namespace_id="n1",
            rf_generator=_rf_gen,
            persist_gist=None,
        )


async def test_gate_pass_consolidates_and_demotes():
    store = _weak_cluster_store()
    # gist (999) ranks top for the historical query → gate passes
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert report.gists_created == 1
    assert report.memories_demoted == 2
    assert store.actions[1]["archived"] is not None
    assert store.actions[2]["archived"] is not None
    assert store.derivations == [(999, [1, 2], report.run_id)]
    assert report.run_id  # non-empty — threaded through for provenance tracing
    assert 999 not in store.deleted


async def test_gate_replays_historical_query_text_through_text_channel():
    """The gate must rank with the same channels as production retrieval
    (ADR-013): a gist that earns its place via the whole-text vote must pass
    the gate, exactly as it would win the production query."""
    store = _weak_cluster_store()
    # Frames-only, competitor 10 (0.6) outranks the gist (0.5) at gate_top_k=1
    # → the gate would reject. The text channel (0.5 + 0.3*0.9 = 0.77) is what
    # puts the gist on top — as it would be for the real query.
    store.add(10, "unrelated live memory", created=NOW)
    store.activation_scores = {10: 0.6, 999: 0.5, 1: 0.55, 2: 0.55}
    store.text_scores = {999: 0.9}
    dreamer = _make_dreamer(store, FakeLLM(), config=DreamConfig(gate_top_k=1))

    report = await dreamer.dream(now=NOW)

    assert store.text_activation_calls, "gate never activated the text channel"
    assert report.gists_created == 1
    assert report.memories_demoted == 2


async def test_gist_provenance_derived_with_dedup_by_source_evidence():
    """ADR-017 §4: a validated gist carries source_type='derived' and the
    dedup-by-source combined evidence — one source repeating (the poisoning
    shape) contributes its max, a distinct unattributed parent adds 1."""
    store = FakeStore()
    store.add(
        1,
        "sensor s1 reported the door open",
        provenance={"source_id": "s1", "evidence_count": 4},
    )
    store.add(
        2,
        "sensor s1 reported the door open again",
        provenance={"source_id": "s1", "evidence_count": 9},
    )
    store.add(3, "the door was seen open")  # no provenance → unattributed n=1
    store.link(1, 2)
    store.link(2, 3)
    q = {"query_text": "door open", "query_rf": {"goals": ["door"]}}
    for aid in (1, 2, 3):
        store.queries_for[aid] = [q]
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6, 3: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert report.gists_created == 1
    prov = store.actions[999]["provenance"]
    assert prov["source_type"] == "derived"
    # s1 group: max(4, 9) = 9; unattributed group: 1 → 10 (never 4+9+1 = 14)
    assert prov["evidence_count"] == 10


async def test_gate_fail_retains_sources_and_removes_gist():
    store = _weak_cluster_store()
    # A strong, unrelated live memory (10) outranks the gist for the historical
    # query; with gate_top_k=1 the gist falls outside the surviving top-k once
    # sources are excluded → gate fails.
    store.add(10, "unrelated strong", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.activation_scores = {10: 0.9, 999: 0.01, 1: 0.5, 2: 0.5}
    dreamer = _make_dreamer(store, FakeLLM(), config=DreamConfig(gate_top_k=1))

    report = await dreamer.dream(now=NOW)

    assert report.gists_created == 0
    assert report.clusters_rejected_by_gate == 1
    assert report.memories_demoted == 0
    assert store.actions[1]["archived"] is None
    assert store.actions[2]["archived"] is None
    assert 999 in store.deleted  # gist removed — no duplication, no forgetting


async def test_no_history_never_demotes():
    """A cluster with no logged queries cannot be validated → not demoted."""
    store = FakeStore()
    store.add(1, "a")
    store.add(2, "b")
    store.link(1, 2)
    store.activation_scores = {999: 0.99}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert report.memories_demoted == 0
    assert store.actions[1]["archived"] is None
    assert 999 in store.deleted


async def test_strong_memories_are_not_candidates():
    store = FakeStore()
    # fresh, high-salience, retrieved memories → strength ~1.0, above threshold
    store.add(1, "fresh a", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.add(2, "fresh b", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.link(1, 2)
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert report.clusters_formed == 0
    assert report.memories_demoted == 0


async def test_singleton_weak_memory_not_clustered():
    store = FakeStore()
    store.add(1, "lonely weak memory")  # weak but no link partner
    dreamer = _make_dreamer(store, FakeLLM())
    report = await dreamer.dream(now=NOW)
    assert report.clusters_formed == 0


async def test_rem_adds_link_on_affirmed_relation():
    store = FakeStore()
    # A—B and B—C linked, A—C not: the two-hop candidate
    store.add(1, "A")
    store.add(2, "B")
    store.add(3, "C")
    store.link(1, 2)
    store.link(2, 3)
    # keep them strong so NREM does nothing; isolate REM
    for aid in (1, 2, 3):
        store.actions[aid].update(salience=0.9, rc=5, created=NOW, last_ret=NOW)
    dreamer = _make_dreamer(store, FakeLLM(relation="YES"))

    report = await dreamer.dream(now=NOW)

    assert report.pairs_judged == 1
    assert report.links_added == 1
    assert frozenset((1, 3)) in store.links


async def test_rem_skips_link_when_relation_denied():
    store = FakeStore()
    store.add(1, "A")
    store.add(2, "B")
    store.add(3, "C")
    store.link(1, 2)
    store.link(2, 3)
    for aid in (1, 2, 3):
        store.actions[aid].update(salience=0.9, rc=5, created=NOW, last_ret=NOW)
    dreamer = _make_dreamer(store, FakeLLM(relation="NO"))

    report = await dreamer.dream(now=NOW)

    assert report.pairs_judged == 1
    assert report.links_added == 0
    assert frozenset((1, 3)) not in store.links


async def test_rem_disabled_by_config():
    store = FakeStore()
    store.add(1, "A")
    store.add(2, "B")
    store.add(3, "C")
    store.link(1, 2)
    store.link(2, 3)
    for aid in (1, 2, 3):
        store.actions[aid].update(salience=0.9, rc=5, created=NOW, last_ret=NOW)
    cfg = DreamConfig(rem_enabled=False)
    dreamer = _make_dreamer(store, FakeLLM(relation="YES"), config=cfg)

    report = await dreamer.dream(now=NOW)

    assert report.pairs_judged == 0
    assert report.links_added == 0


# --- #adr-review (2026-07-07) hardening ------------------------------------


async def test_gate_fallback_synthesizes_queries_when_no_history():
    """The gate's blind spot: it only validates against real query_logs, but
    the memories nearest dormancy are exactly the ones nobody has searched
    for. With no history, synthesize plausible queries from source text and
    validate against those instead of refusing to demote outright."""
    store = FakeStore()
    store.add(1, "interview prep with recruiter")
    store.add(2, "phone screen with recruiter")
    store.link(1, 2)
    # no store.queries_for entries — the blind-spot case
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    llm = FakeLLM(synthetic_queries=["recruiter interview questions"])
    dreamer = _make_dreamer(store, llm)

    report = await dreamer.dream(now=NOW)

    assert report.gists_created == 1
    assert report.memories_demoted == 2
    assert report.synthetic_gate_uses == 1
    assert report.clusters[0].synthetic_queries is True


async def test_gate_fallback_disabled_ignores_available_synthetic_queries():
    """synthetic_query_fallback=False must suppress the fallback even when the
    LLM would have produced usable queries — no history still means no
    demotion."""
    store = FakeStore()
    store.add(1, "a")
    store.add(2, "b")
    store.link(1, 2)
    store.activation_scores = {999: 0.99}
    cfg = DreamConfig(synthetic_query_fallback=False)
    llm = FakeLLM(synthetic_queries=["something"])
    dreamer = _make_dreamer(store, llm, config=cfg)

    report = await dreamer.dream(now=NOW)

    assert report.memories_demoted == 0
    assert report.synthetic_gate_uses == 0
    assert 999 in store.deleted


async def test_demotion_inherits_external_links_onto_gist():
    """Archiving a cluster must not orphan its external neighbors — the gist
    inherits them so graph-hop retrieval paths through the cluster survive."""
    store = _weak_cluster_store()
    # 3 is a strong, still-live neighbor linked to 1 only — the external link
    # the gist must inherit once 1 and 2 are archived.
    store.add(
        3, "external strong neighbor", salience=0.9, rc=5, created=NOW, last_ret=NOW
    )
    store.link(1, 3)
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6, 3: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert report.memories_demoted == 2
    assert report.links_inherited == 1
    assert report.clusters[0].links_inherited == 1
    assert frozenset((999, 3)) in store.links


def _relative_forgetting_store():
    """20 unrehearsed memories in the fixed threshold's blind zone: the
    weakest five (~0.39 strength) sit above 0.35, so a fixed cutoff flags
    nothing, but they are clearly this tenant's dormant tail."""
    store = FakeStore()
    for i in range(1, 21):
        # sal=0.5, rc=0 → strength is pure decay: 230h → ~0.39, 210h → ~0.42
        age = 230 if i <= 5 else 210
        store.add(i, f"memory {i}", created=NOW - timedelta(hours=age))
    store.link(1, 2)  # give the weakest pair a link so they can cluster
    q = {"query_text": "q", "query_rf": {"goals": ["q"]}}
    store.queries_for[1] = [q]
    store.queries_for[2] = [q]
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    return store


async def test_adaptive_dormancy_percentile_enables_relative_forgetting():
    """A fixed 0.35 threshold calls all of these memories 'strong', but the
    weakest five are this tenant's own dormant tail — dormancy_percentile
    flags the bottom quartile relative to the tenant's distribution instead
    of a global constant (within the absolute ceiling, tested separately)."""
    cfg = DreamConfig(dormancy_percentile=0.25, dormancy_percentile_min_samples=20)
    dreamer = _make_dreamer(_relative_forgetting_store(), FakeLLM(), config=cfg)

    report = await dreamer.dream(now=NOW)

    assert report.dormancy_threshold_used > DreamConfig().dormancy_threshold
    assert report.clusters_formed == 1
    assert report.memories_demoted == 2

    # Same data, fixed threshold: nothing looks weak, so nothing clusters.
    dreamer2 = _make_dreamer(_relative_forgetting_store(), FakeLLM())
    report2 = await dreamer2.dream(now=NOW)
    assert report2.clusters_formed == 0


async def test_dormancy_percentile_ceiling_protects_healthy_corpus():
    """On a corpus where everything is genuinely strong, a percentile would
    flag the bottom slice for demotion by construction — the absolute ceiling
    caps the adaptive cutoff so a healthy tenant dreams up no gists."""
    store = FakeStore()
    for i in range(1, 21):
        store.add(i, f"memory {i}", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.link(1, 2)
    cfg = DreamConfig(dormancy_percentile=0.25, dormancy_percentile_min_samples=20)
    dreamer = _make_dreamer(store, FakeLLM(), config=cfg)

    report = await dreamer.dream(now=NOW)

    assert report.dormancy_threshold_used == cfg.dormancy_percentile_ceiling
    assert report.clusters_formed == 0
    assert report.memories_demoted == 0


async def test_adaptive_dormancy_percentile_ignored_below_min_samples():
    """Too few candidates to trust a percentile — falls back to the fixed
    dormancy_threshold rather than computing noise."""
    store = FakeStore()
    store.add(1, "fresh a", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.add(2, "fresh b", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.link(1, 2)
    cfg = DreamConfig(dormancy_percentile=0.25, dormancy_percentile_min_samples=20)
    dreamer = _make_dreamer(store, FakeLLM(), config=cfg)

    report = await dreamer.dream(now=NOW)

    assert report.dormancy_threshold_used == cfg.dormancy_threshold
    assert report.clusters_formed == 0


# --- run lifecycle (ADR-016) --------------------------------------------------


async def test_dream_run_lifecycle_completed():
    """Every pass opens a dream_runs row, records its gist as pending before
    the gate, and closes the row with status + report."""
    store = _weak_cluster_store()
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    run = store.dream_runs[report.run_id]
    assert run["status"] == "completed"
    assert run["agent"] == "a1" and run["ns"] is None
    assert (report.run_id, 999) in store.pending_log  # recorded before the gate
    # ...and RESOLVED on completion: every pending gist either committed its
    # demotion (real memory) or was deleted; a completed run must never look
    # unresolved to the sweep's list_tenants, or the tenant is rescanned
    # every night forever.
    assert run["pending"] == []
    assert run["report"]["gists_created"] == 1


async def test_dream_run_marked_failed_on_error():
    class ExplodingStore(FakeStore):
        async def get_linked_action_ids(self, *a, **kw):
            raise RuntimeError("boom")

    store = ExplodingStore()
    store.add(1, "a")
    store.add(2, "b")
    dreamer = _make_dreamer(store, FakeLLM())

    with pytest.raises(RuntimeError):
        await dreamer.dream(now=NOW)

    (run,) = store.dream_runs.values()
    assert run["status"] == "failed"
    assert run["report"] is None


async def test_gate_fail_still_records_pending_gist():
    """A gate-rejected gist is deleted, but it was pending first — so a crash
    between persist and delete leaves it discoverable by the janitor."""
    store = _weak_cluster_store()
    store.add(10, "unrelated strong", salience=0.9, rc=5, created=NOW, last_ret=NOW)
    store.activation_scores = {10: 0.9, 999: 0.01, 1: 0.5, 2: 0.5}
    dreamer = _make_dreamer(store, FakeLLM(), config=DreamConfig(gate_top_k=1))

    report = await dreamer.dream(now=NOW)

    run = store.dream_runs[report.run_id]
    assert (report.run_id, 999) in store.pending_log
    assert 999 in store.deleted
    assert run["status"] == "completed"
    assert run["pending"] == []  # resolved on completion — nothing left to sweep


# --- targeted replay-strengthening (ADR-015 Phase 2 step 5) -------------------


def _replay_scenario_store():
    """Weak cluster {1, 2} plus a weak bystander (3) that keeps ranking in the
    gate's surviving top-k — the replay-strengthening target."""
    store = _weak_cluster_store()
    store.add(3, "weak but still ranking")
    store.activation_scores = {999: 0.95, 3: 0.8, 1: 0.6, 2: 0.6}
    return store


async def test_replay_strengthening_refreshes_weak_survivors():
    store = _replay_scenario_store()
    cfg = DreamConfig(replay_strengthening=True)
    dreamer = _make_dreamer(store, FakeLLM(), config=cfg)

    report = await dreamer.dream(now=NOW)

    # 3 was weak, kept ranking, and was not demoted → refreshed. The demoted
    # sources (1, 2) and the gist (999, not weak) are never refreshed.
    assert store.replays == [[3]]
    assert store.actions[3]["replayed"] is not None
    assert report.replay_strengthened == 1
    assert report.memories_demoted == 2


async def test_replay_strengthening_off_by_default():
    store = _replay_scenario_store()
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert store.replays == []
    assert report.replay_strengthened == 0


# --- PR #61 review hardening ---------------------------------------------------


async def test_scope_busy_skips_pass_entirely():
    """start_dream_run returning False (another pass holds the scope lease)
    must skip the whole pass: no candidates scanned, nothing persisted."""
    store = _weak_cluster_store()
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())
    # occupy the scope: a running row for the same agent
    await store.start_dream_run("t1", "other-run", agent_id="a1")

    report = await dreamer.dream(now=NOW)

    assert report.skipped is not None
    assert report.candidates_considered == 0
    assert report.gists_created == 0
    assert store.actions[1]["archived"] is None
    assert report.run_id not in store.dream_runs  # no row was opened


async def test_failed_pass_deletes_its_uncommitted_gists():
    """A pass that fails AFTER persisting a gist but BEFORE its demotion
    commits must delete that gist on the way out — otherwise an unvalidated
    memory stays live forever (the janitor only covers hard kills)."""

    class DemoteExplodes(FakeStore):
        async def demote_cluster(self, *a, **kw):
            raise RuntimeError("boom mid-demotion")

    store = DemoteExplodes()
    store.add(1, "interview prep with recruiter")
    store.add(2, "phone screen with recruiter")
    store.link(1, 2)
    q = {"query_text": "recruiter", "query_rf": {"goals": ["recruiter"]}}
    store.queries_for[1] = [q]
    store.queries_for[2] = [q]
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    with pytest.raises(RuntimeError):
        await dreamer.dream(now=NOW)

    (run,) = store.dream_runs.values()
    assert run["status"] == "failed"
    assert 999 in store.deleted  # the unvalidated gist did not survive
    assert run["pending"] == []  # cleaned, so the janitor won't rescan
    assert store.actions[1]["archived"] is None  # sources untouched


async def test_failed_pass_keeps_gists_whose_demotion_committed():
    """Failure cleanup must only delete gists WITHOUT provenance — a cluster
    whose demotion committed before the failure is a real consolidation."""

    class RemExplodes(FakeStore):
        async def list_action_ids(self, *a, **kw):
            raise RuntimeError("boom in REM")  # after NREM demoted cluster 1

    store = RemExplodes()
    store.add(1, "interview prep with recruiter")
    store.add(2, "phone screen with recruiter")
    store.link(1, 2)
    q = {"query_text": "recruiter", "query_rf": {"goals": ["recruiter"]}}
    store.queries_for[1] = [q]
    store.queries_for[2] = [q]
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    with pytest.raises(RuntimeError):
        await dreamer.dream(now=NOW)

    assert 999 not in store.deleted  # committed consolidation survives
    assert store.actions[1]["archived"] is not None
    (run,) = store.dream_runs.values()
    assert run["status"] == "failed"
    assert run["pending"] == []


async def test_raced_demotion_deletes_gist_and_retains_sources():
    """demote_cluster returning (0, 0) — sources already archived by another
    actor — means the gist earned nothing: it is deleted, not double-counted."""

    class RacedStore(FakeStore):
        async def demote_cluster(self, *a, **kw):
            # another actor archived the sources between gate and demotion
            return 0, 0

    store = RacedStore()
    store.add(1, "interview prep with recruiter")
    store.add(2, "phone screen with recruiter")
    store.link(1, 2)
    q = {"query_text": "recruiter", "query_rf": {"goals": ["recruiter"]}}
    store.queries_for[1] = [q]
    store.queries_for[2] = [q]
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert report.memories_demoted == 0
    assert 999 in store.deleted
    assert store.derivations == []  # no provenance for a demotion that didn't happen


async def test_rehearsed_mid_pass_source_aborts_demotion():
    """A source retrieved by live traffic after the scan snapshot is no longer
    the weak memory the gate validated — the whole cluster is retained."""

    class RehearsedMidPass(FakeStore):
        """Live traffic retrieves source 2 while the dreamer is busy with its
        LLM calls — after the candidate scan, before demotion."""

        async def get_queries_for_actions(self, tenant_id, action_ids, *, limit=50):
            self.actions[2]["last_ret"] = NOW + timedelta(minutes=5)
            return await super().get_queries_for_actions(
                tenant_id, action_ids, limit=limit
            )

    store = RehearsedMidPass()
    store.add(1, "interview prep with recruiter")
    store.add(2, "phone screen with recruiter")
    store.link(1, 2)
    q = {"query_text": "recruiter", "query_rf": {"goals": ["recruiter"]}}
    store.queries_for[1] = [q]
    store.queries_for[2] = [q]
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(store, FakeLLM())

    report = await dreamer.dream(now=NOW)

    assert store.demote_calls and store.demote_calls[0]["since"] == NOW
    assert report.memories_demoted == 0
    assert store.actions[1]["archived"] is None
    assert store.actions[2]["archived"] is None
    assert 999 in store.deleted


async def test_rem_window_rotates_with_run_id():
    """The REM window must not be a fixed lowest-id prefix: with more
    candidates than rem_max_pairs, different runs judge different pairs
    (offset derived from run_id), deterministically for a given run."""
    from pesto_core.long_term.consolidation.report import DreamReport

    def _rem_store():
        store = FakeStore()
        # star graph around bridge 2: candidates (1,3), (1,4), (3,4)
        for aid, text in ((1, "A"), (2, "B"), (3, "C"), (4, "D")):
            store.add(aid, text, salience=0.9, rc=5, created=NOW, last_ret=NOW)
        store.link(1, 2)
        store.link(2, 3)
        store.link(2, 4)
        return store

    async def judged_prompt(run_id: str) -> str:
        store = _rem_store()
        llm = FakeLLM(relation="NO")
        dreamer = _make_dreamer(store, llm, config=DreamConfig(rem_max_pairs=1))
        report = DreamReport(tenant_id="t1", scope="agent:a1", run_id=run_id)
        await dreamer._run_rem(report)
        assert report.pairs_judged == 1
        return llm.prompts[-1]

    run_ids = ("run-a", "run-b", "run-c", "run-d", "run-e")
    prompts = {rid: await judged_prompt(rid) for rid in run_ids}
    # deterministic for a given run_id
    assert prompts["run-a"] == await judged_prompt("run-a")
    # rotation reaches more than one distinct pair across run_ids
    assert len(set(prompts.values())) > 1


# --- LIT-049: the gate ranks against the post-archive world --------------------


def _link_boost_store(activation_scores):
    """Weak cluster {1, 2}, a live competitor (10), and the gist (999) linked
    to its own sources — the add path links a gist to the memories it
    summarizes, so during the gate the sources lend it their spreading-
    activation bonus."""
    store = _weak_cluster_store()
    store.add(10, "unrelated competitor", created=NOW)
    store.link(999, 1)
    store.link(999, 2)
    store.activation_scores = activation_scores
    return store


async def test_gate_rejects_gist_that_ranks_only_via_source_link_boost():
    """On its own merits the gist (0.80) loses to the competitor (0.85); only
    the link bonus from its still-live sources (0.1 * mean(0.9, 0.9)) lifts
    it past. That boost vanishes the moment the sources are archived, so the
    gate must rank with the sources excluded — and reject this cluster."""
    store = _link_boost_store({1: 0.9, 2: 0.9, 10: 0.85, 999: 0.80})
    dreamer = _make_dreamer(store, FakeLLM(), config=DreamConfig(gate_top_k=1))

    report = await dreamer.dream(now=NOW)

    assert report.gists_created == 0
    assert report.clusters_rejected_by_gate == 1
    assert report.memories_demoted == 0
    assert store.actions[1]["archived"] is None
    assert store.actions[2]["archived"] is None
    assert 999 in store.deleted  # rejected gist removed — no duplication


async def test_gate_passes_gist_that_ranks_on_own_merits_without_sources():
    """The exclusion must not over-correct: a gist that wins with its sources
    gone (no pool slots, no link bonus) is exactly the covering summary the
    gate exists to validate — it still passes."""
    store = _link_boost_store({999: 0.95, 1: 0.9, 2: 0.9, 10: 0.5})
    dreamer = _make_dreamer(store, FakeLLM(), config=DreamConfig(gate_top_k=1))

    report = await dreamer.dream(now=NOW)

    assert report.gists_created == 1
    assert report.memories_demoted == 2
    assert store.actions[1]["archived"] is not None
    assert store.actions[2]["archived"] is not None
    assert 999 not in store.deleted


# --- First repair wave: avalanche smoothing + gist retention (ADR-020) ---


def _cohort_store(n=8, *, created=OLD, linked=True):
    """n weak memories, all born together and mutually linked — the
    burst-cohort shape that produces an avalanche in one pass."""
    store = FakeStore()
    q = {"query_text": "cohort", "query_rf": {"goals": ["cohort"]}}
    for i in range(1, n + 1):
        store.add(i, f"cohort memory {i}", created=created)
        store.queries_for[i] = [q]
    if linked:
        for i in range(2, n + 1):
            store.link(1, i)
    return store


async def test_demotion_budget_defers_whole_cluster_and_caps_the_pass():
    """I3: a pass may never archive more than the budget, and an overflowing
    cluster is deferred intact — never partially demoted, never gisted."""
    store = _cohort_store(n=8)
    store.activation_scores = {999: 0.95, **{i: 0.6 for i in range(1, 9)}}
    dreamer = _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotions_per_run=4)
    )

    report = await dreamer.dream(now=NOW)

    # The 8-member component is split into budget-sized slices (4 + 4): the
    # first fits and demotes, the second is deferred to a later pass. The
    # budget is never exceeded, and the pass still makes forward progress.
    assert report.demotion_budget == 4
    assert report.memories_demoted == 4
    assert report.clusters_skipped_by_budget == 1
    assert report.gists_created == 1, "deferred slice must not spend an LLM call"
    assert sum(store.actions[i]["archived"] is not None for i in range(1, 9)) == 4


async def test_demotion_budget_admits_clusters_that_fit():
    """The budget defers, it does not disable: a cluster within budget still
    demotes normally, so total compression is spread rather than lost."""
    store = _cohort_store(n=2)
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotions_per_run=4)
    )

    report = await dreamer.dream(now=NOW)

    assert report.memories_demoted == 2
    assert report.clusters_skipped_by_budget == 0


async def test_demotion_fraction_budget_resolves_against_live_corpus():
    """The fractional knob is denominated in the scope's live rows, so the
    budget scales with the tenant instead of being a fixed absolute."""
    store = _cohort_store(n=4)
    for i in range(100, 116):  # 16 strong live rows → 20 live total
        store.add(i, f"strong {i}", created=NOW)
    store.activation_scores = {999: 0.95, **{i: 0.6 for i in range(1, 5)}}
    dreamer = _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotion_fraction=0.10)
    )

    report = await dreamer.dream(now=NOW)

    # 20 live × 0.10 = 2 → the 4-member component splits into 2 + 2; the first
    # slice demotes and exhausts the budget, the second waits for a later pass.
    assert report.demotion_budget == 2
    assert report.memories_demoted == 2
    assert report.clusters_skipped_by_budget == 1


async def test_demotion_budget_floors_at_min_cluster_size():
    """A tiny corpus must still be able to demote its smallest legal cluster —
    otherwise the fraction silently disables consolidation for small tenants."""
    store = _cohort_store(n=2)
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6}
    dreamer = _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotion_fraction=0.01)
    )

    report = await dreamer.dream(now=NOW)

    assert report.demotion_budget == 2  # floored at min_cluster_size, not 0
    assert report.memories_demoted == 2


async def test_jitter_desynchronizes_a_birth_cohort():
    """I3 de-synchronization: with jitter on, a same-strength cohort no longer
    crosses into candidacy as one block — some members are held back."""
    # Strength just under the threshold, so a -jitter cutoff spares a member.
    borderline = NOW - timedelta(hours=168 * 1.55)
    store = _cohort_store(n=12, created=borderline)
    store.activation_scores = {999: 0.95, **{i: 0.6 for i in range(1, 13)}}
    plain = await _make_dreamer(store, FakeLLM()).dream(now=NOW)

    store2 = _cohort_store(n=12, created=borderline)
    store2.activation_scores = dict(store.activation_scores)
    jittered = await _make_dreamer(
        store2, FakeLLM(), config=DreamConfig(dormancy_jitter=0.15)
    ).dream(now=NOW)

    assert plain.memories_demoted == 12, "baseline: the whole cohort demotes"
    assert jittered.memories_demoted < plain.memories_demoted


async def test_jitter_is_deterministic_across_passes():
    """A memory's effective cutoff must be a property of the row, not of the
    pass — otherwise candidacy flickers and hysteresis is impossible."""
    cfg = DreamConfig(dormancy_jitter=0.2)
    first = [effective_dormancy_threshold(i, 0.35, config=cfg) for i in range(50)]
    second = [effective_dormancy_threshold(i, 0.35, config=cfg) for i in range(50)]
    assert first == second
    assert all(0.35 * 0.8 <= t <= 0.35 * 1.2 for t in first)
    assert len(set(first)) > 40, "jitter must actually spread the cohort"


async def test_jitter_never_exceeds_percentile_ceiling():
    """A +jitter draw must not defeat 'genuinely strong is never flagged'."""
    cfg = DreamConfig(dormancy_jitter=0.5, dormancy_percentile=0.25)
    worst = max(effective_dormancy_threshold(i, 0.5, config=cfg) for i in range(200))
    assert worst <= cfg.dormancy_percentile_ceiling


async def test_gist_immunity_exempts_young_derived_rows():
    """I4: a freshly born gist is not a demotion candidate, so a synchronized
    gist cohort cannot re-arm the echo two half-lives later."""
    cfg = DreamConfig(gist_immunity_half_lives=2.0)
    young_gist = candidate_strength(
        0.5, 0, NOW - timedelta(hours=168), None, None, True, config=cfg, now=NOW
    )
    old_gist = candidate_strength(
        0.5, 0, NOW - timedelta(hours=168 * 3), None, None, True, config=cfg, now=NOW
    )
    same_age_plain = candidate_strength(
        0.5, 0, NOW - timedelta(hours=168), None, None, False, config=cfg, now=NOW
    )

    assert young_gist is None, "young gist must be immune"
    assert old_gist is not None, "immunity expires"
    assert same_age_plain is not None, "immunity applies to derived rows only"


async def test_gist_half_life_multiplier_slows_only_derived_decay():
    """I4: derived rows decay slower in candidacy scoring; ordinary memories
    are untouched, and the divergence is conservative (gists score higher)."""
    cfg = DreamConfig(gist_half_life_multiplier=3.0)
    args = (0.5, 0, NOW - timedelta(hours=168 * 2), None, None)
    gist = candidate_strength(*args, True, config=cfg, now=NOW)
    plain = candidate_strength(*args, False, config=cfg, now=NOW)
    baseline = candidate_strength(*args, True, config=DreamConfig(), now=NOW)

    assert gist > plain, "retention class must retain gists longer"
    assert plain == baseline, "non-derived scoring must be unchanged"


async def test_immune_gist_excluded_from_candidacy_in_a_real_pass():
    """End to end: an immune gist is reported, never clustered, never demoted."""
    store = _cohort_store(n=2)
    store.add(
        50,
        "young gist",
        created=NOW - timedelta(hours=24),
        provenance={"source_type": "derived"},
    )
    store.link(1, 50)
    store.activation_scores = {999: 0.95, 1: 0.6, 2: 0.6, 50: 0.6}
    dreamer = _make_dreamer(
        store, FakeLLM(), config=DreamConfig(gist_immunity_half_lives=2.0)
    )

    report = await dreamer.dream(now=NOW)

    assert report.gists_immune == 1
    assert store.actions[50]["archived"] is None
    assert 50 not in [i for c in store.derivations for i in c[1]]


async def test_repair_wave_defaults_are_off():
    """The knobs ship inert: an unconfigured DreamConfig must reproduce
    pre-ADR-020 behavior exactly, so the wave is opt-in per deployment."""
    cfg = DreamConfig()
    assert cfg.max_demotions_per_run is None
    assert cfg.max_demotion_fraction is None
    assert cfg.dormancy_jitter == 0.0
    assert cfg.gist_half_life_multiplier == 1.0
    assert cfg.gist_immunity_half_lives == 0.0
    assert effective_dormancy_threshold(7, 0.35, config=cfg) == 0.35
    args = (0.5, 0, NOW - timedelta(hours=168 * 2), None, None)
    assert candidate_strength(*args, True, config=cfg, now=NOW) == candidate_strength(
        *args, False, config=cfg, now=NOW
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_demotions_per_run": 1},  # below min_cluster_size
        {"max_demotion_fraction": 0.0},
        {"max_demotion_fraction": 1.5},
        {"dormancy_jitter": 1.0},
        {"dormancy_jitter": -0.1},
        {"gist_half_life_multiplier": 0.5},  # would decay gists FASTER
        {"gist_immunity_half_lives": -1.0},
    ],
)
def test_repair_wave_config_validation(kwargs):
    with pytest.raises(ValueError):
        DreamConfig(**kwargs)


async def test_oversized_component_is_split_not_deferred_forever():
    """Regression (LIT-058 calibration): a component larger than the budget
    must be split into slices that fit, not deferred every pass. Deferring it
    let the component absorb newly-weak neighbours and grow (79 → 168 over
    seven passes in the canonical harness), ending compression permanently."""
    store = _cohort_store(n=20)  # one 20-member component, budget 6
    store.activation_scores = {999: 0.95, **{i: 0.6 for i in range(1, 21)}}
    dreamer = _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotions_per_run=6)
    )

    report = await dreamer.dream(now=NOW)

    assert report.clusters_formed > 1, "oversized component must be split"
    assert all(len(c.source_ids) <= 6 for c in report.clusters), (
        "every slice must fit the budget"
    )
    assert report.memories_demoted > 0, "the pass must make forward progress"
    assert report.memories_demoted <= 6, "and still respect the budget"


async def test_split_slices_are_weakest_first_and_deterministic():
    """Slices compress the memories nearest dormancy first, and the same
    corpus produces the same slices on every pass (reproducible passes)."""
    store = FakeStore()
    # Strength decreases with age: ids 1..9, id 1 oldest/weakest.
    for i in range(1, 10):
        store.add(i, f"m{i}", created=NOW - timedelta(hours=168 * (12 - i)))
    for i in range(2, 10):
        store.link(1, i)
    strengths = {i: 1.0 / i for i in range(1, 10)}

    first = await _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotions_per_run=3)
    )._cluster(list(range(1, 10)), max_size=3, strength_by_id=strengths)
    second = await _make_dreamer(
        store, FakeLLM(), config=DreamConfig(max_demotions_per_run=3)
    )._cluster(list(range(1, 10)), max_size=3, strength_by_id=strengths)

    assert first == second, "clustering must be deterministic"
    assert all(len(c) <= 3 for c in first)
    # Weakest (largest id under 1/i) land in the first slice.
    assert set(first[0]) == {7, 8, 9}


async def test_split_drops_a_sub_min_cluster_tail():
    """A trailing slice below min_cluster_size is not a cluster — those rows
    stay live and rejoin a component next pass rather than being gisted."""
    store = FakeStore()
    for i in range(1, 6):
        store.add(i, f"m{i}")
    dreamer = _make_dreamer(store, FakeLLM(), config=DreamConfig())
    slices = dreamer._split_component(
        [1, 2, 3, 4, 5], 2, {i: 0.1 * i for i in range(1, 6)}
    )

    assert [len(s) for s in slices] == [2, 2], "the 1-row tail is dropped"
    assert sorted(i for s in slices for i in s) == [1, 2, 3, 4]
