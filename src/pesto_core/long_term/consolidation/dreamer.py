"""The dream worker: NREM consolidation + REM link discovery (ADR-015 Phase 2).

A ``Dreamer`` runs one idle-time pass for a single tenant + scope (an agent's
private space, or a namespace). It is dependency-injected — the store, embedder,
LLM, reference-frame generator, and gist-persist callback are all passed in — so
the orchestration is testable without a database or a live model, and so it
never reaches around the isolation boundary (every store call carries the
tenant, and the scope is fixed at construction).

Governing invariant (ADR-015): nothing is demoted until a validated covering
gist exists. Concretely, a cluster's sources are archived only after (1) a gist
is synthesized and persisted, and (2) the replay-validation gate confirms the
gist still answers the queries those sources historically answered. If the gate
fails, the gist is removed and the sources stay live — the pass forgets nothing
it cannot replace.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from hashlib import sha256
from itertools import combinations
from typing import TYPE_CHECKING, Awaitable, Callable
from uuid import uuid4

from loguru import logger

from ...reference_frame import ReferenceFrame
from ..activation_retrieval import rank_candidates
from ..receipts import DREAM_PURGE_REASON, DREAM_SUPERSEDE_REASON
from ..salience import combine_evidence, dormancy_jitter_factor, memory_strength
from .config import DreamConfig
from .prompts import (
    SUPERSESSION_SCHEMA,
    gist_prompt,
    parse_relation,
    parse_synthetic_queries,
    parse_update_verdict,
    relation_prompt,
    supersession_prompt,
    synthetic_queries_prompt,
)
from .report import ClusterOutcome, DreamReport, SupersessionOutcome
from .supersede import candidate_pairs

if TYPE_CHECKING:
    from ...embed import Embedder
    from ...llm.base import LLMClient
    from ..store import MemoryStore

# persist_gist(text, rf, salience, *, namespace_id, agent_id, provenance)
# -> new action_id. provenance is the gist's epistemic payload as a dict
# (ADR-017): source_type="derived" + dedup-by-source combined evidence.
PersistGist = Callable[..., Awaitable[int]]
RFGenerator = Callable[[str], Awaitable[ReferenceFrame]]


def candidate_strength(
    salience: float,
    retrieval_count: int,
    created_at: datetime | None,
    last_retrieved_at: datetime | None,
    replayed_at: datetime | None,
    is_derived: bool,
    *,
    config: DreamConfig,
    now: datetime,
) -> float | None:
    """Dormancy-candidacy strength of one row under the gist retention class
    (ADR-020, I4). Returns None when the row is immune this pass — a derived
    row younger than ``gist_immunity_half_lives`` base half-lives is not a
    candidate and is excluded from the pass's percentile distribution.

    Derived rows (consolidation gists) are otherwise scored on
    ``half_life_hours × gist_half_life_multiplier`` — candidacy only;
    retrieval decay is untouched, the conservative-direction divergence
    documented on ``memory_strength``. Module-level so the longitudinal
    harness's dormancy snapshot records exactly what the dreamer decides
    (call, don't copy).
    """
    if is_derived and config.gist_immunity_half_lives > 0.0 and created_at is not None:
        age_hours = (now - created_at).total_seconds() / 3600.0
        if age_hours < config.gist_immunity_half_lives * config.half_life_hours:
            return None
    half_life = config.half_life_hours
    if is_derived:
        half_life *= config.gist_half_life_multiplier
    return memory_strength(
        salience,
        retrieval_count,
        created_at,
        last_retrieved_at,
        replayed_at=replayed_at,
        now=now,
        half_life_hours=half_life,
    )


def effective_dormancy_threshold(
    action_id: int, base: float, *, config: DreamConfig
) -> float:
    """Per-memory candidacy cutoff: base threshold × deterministic jitter
    (ADR-020, I3). A same-day cohort stops crossing in one avalanche because
    each member carries its own (stable) cutoff. In percentile mode the
    jittered cutoff is still clamped to the absolute ceiling — "genuinely
    strong in absolute terms is never flagged" (PR #61 review) survives a
    +jitter draw. Module-level for the same reason as ``candidate_strength``:
    the harness's dormancy snapshot must judge candidacy by the production
    rule, not a copy of it.
    """
    if config.dormancy_jitter <= 0.0:
        return base
    threshold = base * dormancy_jitter_factor(action_id, config.dormancy_jitter)
    if config.dormancy_percentile is not None:
        threshold = min(threshold, config.dormancy_percentile_ceiling)
    return threshold


class Dreamer:
    def __init__(
        self,
        store: "MemoryStore",
        embedder: "Embedder",
        llm_client: "LLMClient",
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        rf_generator: RFGenerator,
        persist_gist: PersistGist,
        config: DreamConfig | None = None,
    ) -> None:
        if (agent_id is None) == (namespace_id is None):
            raise ValueError(
                "Dreamer requires exactly one of agent_id / namespace_id "
                "(dreaming never crosses the scope boundary)"
            )
        self.store = store
        self.embedder = embedder
        self.llm = llm_client
        self.tenant_id = tenant_id
        self.agent_id = agent_id
        self.namespace_id = namespace_id
        self.rf_generator = rf_generator
        self.persist_gist = persist_gist
        self.config = config or DreamConfig()

    @property
    def _scope_label(self) -> str:
        return (
            f"namespace:{self.namespace_id}"
            if self.namespace_id is not None
            else f"agent:{self.agent_id}"
        )

    async def dream(
        self,
        *,
        now: datetime | None = None,
        run_id: str | None = None,
        prestarted: bool = False,
    ) -> DreamReport:
        """Run a full pass: supersession, then NREM, then REM.

        Supersession judges fresh notes as well as old ones. NREM still
        waits for dormancy. REM then looks for new associative links.

        Every pass opens a dream_runs row and closes it in all outcomes
        ('completed' with the report, 'failed' on error — after deleting its
        own unvalidated gists). A pass killed hard (no exception path) leaves
        a stale 'running' row for the janitor. A pass that cannot open a row
        because the scope is already dreaming returns a skipped report and
        touches nothing.
        """
        report = DreamReport(
            tenant_id=self.tenant_id,
            scope=self._scope_label,
            run_id=run_id or str(uuid4()),
        )
        started = prestarted or await self.store.start_dream_run(
            self.tenant_id,
            report.run_id,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
        )
        if not started:
            report.skipped = "another dream pass is running for this scope"
            logger.info("dream pass {} skipped: scope busy", self._scope_label)
            return report
        self._pending_gists: list[int] = []
        try:
            if self.config.supersession_enabled:
                await self._run_supersession(report)
            await self._run_nrem(report, now=now or datetime.now(UTC))
            if self.config.rem_enabled:
                await self._run_rem(report)
        except Exception:
            # A gracefully-failing pass cleans up after itself: any gist it
            # persisted whose demotion never committed is an unvalidated
            # memory that would otherwise stay live forever (the janitor only
            # covers hard kills and prior cleanup failures). Best-effort — if
            # cleanup itself dies, the janitor's failed-run sweep finishes it.
            try:
                await self._delete_uncommitted_gists(report.run_id)
            except Exception:
                logger.exception(
                    "dream pass {} failed AND could not clean its pending "
                    "gists — janitor will collect run {}",
                    self._scope_label,
                    report.run_id,
                )
            await self.store.finish_dream_run(
                self.tenant_id, report.run_id, status="failed", report=None
            )
            raise
        # Success resolves every pending gist: committed ones are real
        # memories with provenance, rejected ones were deleted. Clear the
        # list BEFORE marking completed — a completed run with a non-empty
        # pending list looks unresolved to list_tenants and would keep this
        # tenant in the nightly sweep forever ("must not be rescanned"
        # contract). If the clear itself dies, the run stays failed-path and
        # the janitor finishes the job.
        await self.store.clear_pending_gists(self.tenant_id, report.run_id)
        await self.store.finish_dream_run(
            self.tenant_id,
            report.run_id,
            status="completed",
            report=report.as_dict(),
        )
        logger.info("dream pass {} → {}", self._scope_label, report.as_dict())
        return report

    async def _delete_uncommitted_gists(self, run_id: str) -> None:
        """Failure-path cleanup: delete this run's gists that demoted nothing.

        A gist with derivation rows completed its demotion atomically and is a
        real, gate-validated memory — kept. One without them never passed (or
        never reached) the gate — deleted, sources untouched. Mirrors the
        janitor's orphan rule so both paths agree on what survives a failure.
        """
        if not self._pending_gists:
            return
        derived = await self.store.get_run_derived_ids(self.tenant_id, run_id)
        for gist_id in self._pending_gists:
            if gist_id not in derived:
                await self._drop_uncommitted_gist(gist_id)
        await self.store.clear_pending_gists(self.tenant_id, run_id)

    async def _drop_uncommitted_gist(self, gist_id: int) -> None:
        """Remove a gist that never became a covering memory.

        The production store purges it and keeps a receipt. A test double
        that only implements delete_memory still drops the row.
        """
        purge = getattr(self.store, "purge_memory", None)
        actor = self.agent_id or "dream"
        if purge is not None:
            await purge(
                self.tenant_id,
                gist_id,
                reason=DREAM_PURGE_REASON,
                actor_agent=actor,
            )
            return
        await self.store.delete_memory(self.tenant_id, gist_id)

    # --- Supersession: newer fact retires an older one -----------------------

    async def _run_supersession(self, report: DreamReport) -> None:
        """Archive an older live note when a newer one updates the same subject.

        Candidates already share a linking tag (goal, entity, or constraint).
        The model must return {"update": true}. Age and strength are ignored.
        A pinned older note is reported and left in search.
        """
        facts = await self.store.list_supersession_facts(
            self.tenant_id,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
        )
        pairs = candidate_pairs(facts, limit=self.config.supersession_max_pairs)
        actor = self.agent_id or "dream"
        for newer, older in pairs:
            report.supersession_pairs_judged += 1
            answer = await self.llm.generate(
                supersession_prompt(older["text"], newer["text"]),
                temperature=0,
                response_schema=SUPERSESSION_SCHEMA,
            )
            if not parse_update_verdict(answer):
                continue
            if older.get("pinned"):
                report.supersessions_pinned += 1
                report.supersessions.append(
                    SupersessionOutcome(
                        newer_id=int(newer["id"]),
                        older_id=int(older["id"]),
                        archived=False,
                        pinned=True,
                        note="pinned — left in place",
                    )
                )
                continue
            await self.store.add_relation(
                self.tenant_id,
                int(newer["id"]),
                int(older["id"]),
                "supersedes",
                actor,
                reason=DREAM_SUPERSEDE_REASON,
            )
            archived = await self.store.archive_actions(
                self.tenant_id,
                [int(older["id"])],
                actor=actor,
                reason=DREAM_SUPERSEDE_REASON,
                related_memory_id=int(newer["id"]),
            )
            if archived:
                report.memories_superseded += archived
            report.supersessions.append(
                SupersessionOutcome(
                    newer_id=int(newer["id"]),
                    older_id=int(older["id"]),
                    archived=bool(archived),
                    pinned=False,
                    note="replaced an older note" if archived else "archive skipped",
                )
            )

    # --- NREM: consolidation -------------------------------------------------

    async def _run_nrem(self, report: DreamReport, *, now: datetime) -> None:
        cfg = self.config
        rows = await self.store.get_consolidation_candidates(
            self.tenant_id,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
            limit=cfg.candidate_scan_limit,
        )
        report.candidates_considered = len(rows)
        salience_by_id: dict[int, float] = {}
        strength_by_id: dict[int, float] = {}
        for aid, sal, rc, created, last_ret, replayed, is_derived in rows:
            strength = candidate_strength(
                sal,
                rc,
                created,
                last_ret,
                replayed,
                is_derived,
                config=cfg,
                now=now,
            )
            if strength is None:
                # Post-birth immunity (ADR-020, I4): a young gist is not a
                # candidate this pass and must not skew the percentile
                # distribution either.
                report.gists_immune += 1
                continue
            salience_by_id[aid] = sal
            strength_by_id[aid] = strength

        threshold = self._dormancy_threshold(list(strength_by_id.values()))
        report.dormancy_threshold_used = threshold
        weak_ids = [
            aid
            for aid, s in strength_by_id.items()
            if s < effective_dormancy_threshold(aid, threshold, config=cfg)
        ]

        budget = await self._demotion_budget()
        report.demotion_budget = budget
        clusters = await self._cluster(
            weak_ids, max_size=budget, strength_by_id=strength_by_id
        )
        report.clusters_formed = len(clusters)
        replay_seen: set[int] = set()
        for member_ids in clusters[: cfg.max_clusters_per_run]:
            would_demote = report.memories_demoted + len(member_ids)
            if budget is not None and would_demote > budget:
                # Per-pass demotion budget (ADR-020, I3): the whole cluster is
                # deferred to a later pass — never partially demoted (the gate
                # validates a cluster, not a subset) and never gisted (no LLM
                # spend on work this pass cannot commit). Checked against
                # cluster size, not the eventual archive count, so the budget
                # is a hard ceiling; a smaller later cluster may still fit.
                report.clusters_skipped_by_budget += 1
                report.clusters.append(
                    ClusterOutcome(
                        member_ids,
                        None,
                        False,
                        None,
                        "skipped — per-pass demotion budget exhausted",
                    )
                )
                continue
            outcome, survivors_seen = await self._consolidate_cluster(
                member_ids,
                salience_by_id,
                run_id=report.run_id,
                not_retrieved_since=now,
            )
            replay_seen |= survivors_seen
            report.clusters.append(outcome)
            if outcome.gist_id is not None:
                report.gists_created += 1
            if outcome.demoted:
                # Count what the DB actually archived, not the cluster size —
                # an already-archived member must not inflate the report.
                report.memories_demoted += outcome.archived
                report.links_inherited += outcome.links_inherited
            else:
                report.clusters_rejected_by_gate += 1
            if outcome.synthetic_queries:
                report.synthetic_gate_uses += 1

        if cfg.replay_strengthening:
            # Targeted replay-strengthening (ADR-015 Phase 2 step 5): weak
            # candidates the gate replays kept ranking — evidence they still
            # pull weight — get a bounded replayed_at refresh so the next
            # sweep doesn't treat them as dormant on age alone. Demoted
            # sources are excluded (they were covered by a gist instead).
            demoted = {
                aid for c in report.clusters if c.demoted for aid in c.source_ids
            }
            targets = sorted((replay_seen & set(weak_ids)) - demoted)
            if targets:
                await self.store.record_replays(self.tenant_id, targets)
                report.replay_strengthened = len(targets)

    def _dormancy_threshold(self, strengths: list[float]) -> float:
        """The weak/strong cutoff for this pass.

        Adaptive per-tenant threshold (#adr-review, 2026-07-07): with enough
        candidates, use the `dormancy_percentile` of THIS pass's own strength
        distribution rather than one fixed number for every tenant. Falls back
        to the fixed `dormancy_threshold` when the feature is off or the
        sample is too small to trust a percentile.
        """
        cfg = self.config
        if (
            cfg.dormancy_percentile is not None
            and len(strengths) >= cfg.dormancy_percentile_min_samples
        ):
            ordered = sorted(strengths)
            idx = min(int(len(ordered) * cfg.dormancy_percentile), len(ordered) - 1)
            # Clamped by the absolute ceiling (PR #61 review): a percentile is
            # relative, so on a healthy corpus (everything strong) it would
            # flag the bottom slice for demotion by construction. "Weak for
            # this tenant" may move the cutoff, but never past "genuinely
            # strong in absolute terms".
            return min(ordered[idx], cfg.dormancy_percentile_ceiling)
        return cfg.dormancy_threshold

    async def _demotion_budget(self) -> int | None:
        """Resolve this pass's demotion budget (ADR-020, I3), or None.

        The fraction knob is resolved against the scope's LIVE row count —
        not the scan-limited candidate list — and floored at min_cluster_size
        so a tiny corpus can still demote its smallest legal cluster. With
        both knobs set, the tighter budget wins.
        """
        cfg = self.config
        budgets: list[int] = []
        if cfg.max_demotions_per_run is not None:
            budgets.append(cfg.max_demotions_per_run)
        if cfg.max_demotion_fraction is not None:
            live_ids = await self.store.list_action_ids(
                self.tenant_id,
                agent_id=self.agent_id,
                namespace_id=self.namespace_id,
            )
            budgets.append(
                max(
                    int(len(live_ids) * cfg.max_demotion_fraction),
                    cfg.min_cluster_size,
                )
            )
        return min(budgets) if budgets else None

    async def _cluster(
        self,
        weak_ids: list[int],
        *,
        max_size: int | None = None,
        strength_by_id: dict[int, float] | None = None,
    ) -> list[list[int]]:
        """Connected components of weak memories under the link graph.

        Only edges between two weak members count, so a cluster is a set of
        aging memories that are already associated — the natural unit to
        compress. Components smaller than min_cluster_size are dropped.

        ``max_size`` (the pass's demotion budget, ADR-020) splits a component
        too large to ever fit that budget into weakest-first slices. Without
        this, a component larger than the budget is deferred every pass while
        *absorbing* newly-weak neighbours — a runaway giant component that
        silently ends compression forever (observed in the LIT-058
        calibration run: one cluster grew 79 → 168 over seven passes, each
        deferred, demoting nothing). Splitting is not partial demotion of a
        validated cluster: each slice is gisted and gated as its own unit, so
        ADR-015's covering-gist invariant holds for exactly the rows archived.
        """
        if len(weak_ids) < self.config.min_cluster_size:
            return []
        links = await self.store.get_linked_action_ids(
            self.tenant_id,
            weak_ids,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
        )
        return await asyncio.to_thread(
            self._cluster_components, weak_ids, links, max_size, strength_by_id
        )

    def _cluster_components(self, weak_ids, links, max_size, strength_by_id):
        weak = set(weak_ids)
        adj: dict[int, set[int]] = {aid: set() for aid in weak_ids}
        for aid, neighbors in links.items():
            if aid not in weak:
                continue
            for n in neighbors:
                if n in weak:
                    adj[aid].add(n)
                    adj[n].add(aid)

        seen: set[int] = set()
        clusters: list[list[int]] = []
        for start in weak_ids:
            if start in seen:
                continue
            stack = [start]
            comp: list[int] = []
            while stack:
                node = stack.pop()
                if node in seen:
                    continue
                seen.add(node)
                comp.append(node)
                stack.extend(adj[node] - seen)
            if len(comp) < self.config.min_cluster_size:
                continue
            for slice_ in self._split_component(comp, max_size, strength_by_id):
                clusters.append(slice_)
        return clusters

    def _split_component(
        self,
        comp: list[int],
        max_size: int | None,
        strength_by_id: dict[int, float] | None,
    ) -> list[list[int]]:
        """Split an over-budget component into weakest-first slices that fit.

        Weakest-first so the memories closest to dormancy compress first;
        deterministic (strength, then id) so a pass is reproducible. A
        trailing slice below min_cluster_size is dropped — those rows stay
        live and rejoin a component next pass.
        """
        if max_size is None or len(comp) <= max_size:
            return [sorted(comp)]
        ordered = sorted(comp, key=lambda a: ((strength_by_id or {}).get(a, 0.0), a))
        return [
            sorted(ordered[i : i + max_size])
            for i in range(0, len(ordered), max_size)
            if len(ordered[i : i + max_size]) >= self.config.min_cluster_size
        ]

    async def _consolidate_cluster(
        self,
        member_ids: list[int],
        salience_by_id: dict[int, float],
        *,
        run_id: str,
        not_retrieved_since: datetime | None = None,
    ) -> tuple[ClusterOutcome, set[int]]:
        """Consolidate one cluster. Also returns the ids the replay gate saw
        surviving in its top-k — the raw material for replay-strengthening."""
        subgraphs = await self.store.get_action_subgraphs(self.tenant_id, member_ids)
        texts = [sg["action_text"] for sg in subgraphs if sg.get("action_text")]
        if not texts:
            return ClusterOutcome(
                member_ids, None, False, None, "no source text"
            ), set()

        query_rows = await self.store.get_queries_for_actions(
            self.tenant_id, member_ids, limit=self.config.gate_query_sample
        )
        synthetic = False
        if not query_rows and self.config.synthetic_query_fallback:
            # Gate blind spot (#adr-review, 2026-07-07): a cluster nearest
            # dormancy is exactly the cluster nobody has searched for, so real
            # history is the least available here — invent plausible queries
            # from the source text so the gate still has something to check.
            synth_texts = await self._synthesize_queries(texts)
            if synth_texts:
                query_rows = [{"query_text": q, "query_rf": None} for q in synth_texts]
                synthetic = True
        query_texts = [q["query_text"] for q in query_rows if q.get("query_text")]

        prompt = gist_prompt(texts, query_texts)
        gist_text = (await self.llm.generate(prompt)).strip()
        if not gist_text:
            return ClusterOutcome(member_ids, None, False, None, "empty gist"), set()

        rf = await self.rf_generator(gist_text)
        salience = max((salience_by_id.get(m, 0.5) for m in member_ids), default=0.5)
        # Gist provenance (ADR-017): derived, with dedup-by-source combined
        # evidence — distinct sources corroborate, repetition from one source
        # (or from unattributed parents, including prior gists) does not.
        gist_provenance = {
            "source_type": "derived",
            "evidence_count": combine_evidence(
                [sg.get("provenance") for sg in subgraphs if sg.get("action_text")]
            ),
        }
        gist_id = await self.persist_gist(
            gist_text,
            rf,
            salience,
            namespace_id=self.namespace_id,
            agent_id=self.agent_id,
            provenance=gist_provenance,
        )
        # Discoverability before provenance: if this pass dies mid-gate, the
        # janitor finds the gist on the run's pending list and cleans it up;
        # the local list powers this pass's own failure-path cleanup.
        await self.store.record_pending_gist(self.tenant_id, run_id, gist_id)
        self._pending_gists.append(gist_id)

        pass_ratio, survivors_seen = await self._replay_gate(
            gist_id, member_ids, query_rows
        )
        gate_ok = (
            pass_ratio is not None and pass_ratio >= self.config.gate_min_pass_ratio
        )
        if not gate_ok:
            # Gist did not earn demotion: remove it so we neither forget nor
            # duplicate. Sources stay live; the cluster is flagged.
            await self._drop_uncommitted_gist(gist_id)
            return ClusterOutcome(
                member_ids,
                None,
                False,
                pass_ratio,
                "gate rejected — sources retained",
                synthetic_queries=synthetic,
            ), survivors_seen

        # Link inheritance (#adr-review, 2026-07-07): archiving a source used
        # to silently drop its action_links, breaking graph-hop retrieval
        # paths through it. Snapshot the cluster's external neighbors, then
        # demote atomically — archive + provenance + re-pointed links commit
        # or roll back together (ADR-015 invariant, enforced by the DB).
        external_neighbors = await self._external_neighbors(member_ids, gist_id)
        archived, links_inherited = await self.store.demote_cluster(
            self.tenant_id,
            gist_id,
            member_ids,
            run_id=run_id,
            inherit_to=sorted(external_neighbors),
            not_retrieved_since=not_retrieved_since,
            actor=self.agent_id or "dream",
        )
        if archived == 0:
            # The demotion didn't happen: a source was rehearsed by live
            # traffic mid-pass (it is no longer the weak memory the gate
            # validated), or another actor archived the sources first. Either
            # way the gist earned nothing — remove it, keep the sources.
            await self._drop_uncommitted_gist(gist_id)
            return ClusterOutcome(
                member_ids,
                None,
                False,
                pass_ratio,
                "demotion aborted (rehearsed mid-pass or raced) — sources retained",
                synthetic_queries=synthetic,
            ), survivors_seen

        return ClusterOutcome(
            member_ids,
            gist_id,
            True,
            pass_ratio,
            "consolidated",
            synthetic_queries=synthetic,
            links_inherited=links_inherited,
            archived=archived,
        ), survivors_seen

    async def _synthesize_queries(self, texts: list[str]) -> list[str]:
        prompt = synthetic_queries_prompt(
            texts, max_queries=self.config.synthetic_query_count
        )
        response = await self.llm.generate(prompt)
        return parse_synthetic_queries(
            response, max_queries=self.config.synthetic_query_count
        )

    async def _external_neighbors(
        self, member_ids: list[int], gist_id: int
    ) -> set[int]:
        """Neighbors of the cluster outside it — what the gist should inherit.

        The gist itself is excluded: it is persisted before this snapshot, and
        its own add path may already have linked it to the sources, which would
        otherwise make it appear as a neighbor of its own cluster.
        """
        links = await self.store.get_linked_action_ids(
            self.tenant_id,
            member_ids,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
        )
        exclude = set(member_ids) | {gist_id}
        neighbors: set[int] = set()
        for neighbor_ids in links.values():
            neighbors.update(n for n in neighbor_ids if n not in exclude)
        return neighbors

    async def _replay_gate(
        self, gist_id: int, source_ids: list[int], query_rows: list[dict]
    ) -> tuple[float | None, set[int]]:
        """Fraction of historical queries the gist still covers in the
        post-archive world — the ranking itself excludes the sources (LIT-049),
        so the gist gets no pool slots or link bonus from the memories it is
        about to replace. Also returns every id seen in a surviving top-k
        (minus the gist) — replay evidence of which other memories still pull
        weight. The ratio is None when there is no query history to validate
        against, which the caller treats as a fail (we never demote on no
        evidence).
        """
        if not query_rows:
            return None, set()
        source_set = set(source_ids)
        cfg = self.config
        passes = 0
        total = 0
        seen: set[int] = set()
        for q in query_rows:
            rf = q.get("query_rf")
            if not rf:
                rf = (await self.rf_generator(q["query_text"])).to_dict()
            ranked = await rank_candidates(
                self.store,
                self.tenant_id,
                rf,
                self.embedder,
                top_k=cfg.gate_top_k,
                agent_id=self.agent_id,
                namespace_id=self.namespace_id,
                half_life_hours=cfg.half_life_hours,
                # Rank exactly as production would: the historical query's
                # text casts its capped ADR-013 vote in the replay too.
                query_text=q.get("query_text"),
                # Rank against the post-archive world: filtering the sources
                # from the OUTPUT is not enough — while live they lend the
                # gist their spreading-activation link bonus, a boost the
                # demotion itself destroys (LIT-049).
                exclude_action_ids=source_set,
            )
            survivors = [aid for aid, _ in ranked]
            seen.update(survivors)
            total += 1
            if gist_id in survivors:
                passes += 1
        seen.discard(gist_id)
        return (passes / total if total else None), seen

    # --- REM: link discovery -------------------------------------------------

    async def _run_rem(self, report: DreamReport) -> None:
        """Insert links between two-hop-related memories the LLM affirms.

        Candidate pairs are (A, C) where A—B and B—C are linked but A—C is not:
        the recombination the ADR calls the shuffled-replay analog. Only new
        links are written — no fabricated memories.

        The judged window ROTATES per run (offset derived from run_id): a
        fixed lowest-id prefix would re-judge the same rem_max_pairs pairs
        every night — rejections are not persisted, so pairs past the window
        would never be reached. Rotation gives every pair a turn across runs
        while staying deterministic for a given run. Persisting rejections so
        they are never re-judged is an ADR-015 open question.
        """
        live_ids = await self.store.list_action_ids(
            self.tenant_id,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
        )
        if len(live_ids) < 3:
            return
        links = await self.store.get_linked_action_ids(
            self.tenant_id,
            live_ids,
            agent_id=self.agent_id,
            namespace_id=self.namespace_id,
        )
        window = await asyncio.to_thread(self._rem_window, links, report.run_id)
        if not window:
            return

        # Fetch texts for the judged window only — the candidate set is
        # O(N²) on a dense graph and fetching every subgraph for 30 judgments
        # was an unbounded IN query.
        text_by_id = await self._texts_for(
            sorted({aid for pair in window for aid in pair})
        )
        for pair in window:
            a, c = sorted(pair)
            ta, tc = text_by_id.get(a), text_by_id.get(c)
            if not ta or not tc:
                continue
            report.pairs_judged += 1
            answer = await self.llm.generate(relation_prompt(ta, tc))
            if parse_relation(answer):
                inserted = await self.store.add_link(self.tenant_id, a, c)
                if inserted:
                    report.links_added += 1

    def _rem_window(self, links, run_id: str):
        """Build and rotate REM candidates away from the event loop."""
        neighbor_set = {aid: set(ns) for aid, ns in links.items()}
        candidates: set[frozenset[int]] = set()
        for neighbors in links.values():
            for a, c in combinations(sorted(set(neighbors)), 2):
                if c in neighbor_set.get(a, set()) or a in neighbor_set.get(c, set()):
                    continue
                candidates.add(frozenset((a, c)))
        if not candidates:
            return []
        ordered = sorted(candidates, key=sorted)
        offset = int(sha256(run_id.encode()).hexdigest(), 16) % len(ordered)
        return (ordered[offset:] + ordered[:offset])[: self.config.rem_max_pairs]

    async def _texts_for(self, ids: list[int]) -> dict[int, str]:
        if not ids:
            return {}
        subgraphs = await self.store.get_action_subgraphs(self.tenant_id, ids)
        return {
            sg["id"]: sg["action_text"]
            for sg in subgraphs
            if sg.get("id") is not None and sg.get("action_text")
        }
