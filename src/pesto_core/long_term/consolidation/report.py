"""Structured result of a dream pass — what it actually did."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class ClusterOutcome:
    source_ids: list[int]
    gist_id: int | None  # None if the gate rejected the cluster
    demoted: bool
    gate_pass_ratio: float | None  # None when no historical queries to replay
    note: str = ""
    # True when the gate was validated against synthesized queries because the
    # cluster had no real query_logs history (#adr-review, 2026-07-07).
    synthetic_queries: bool = False
    # External (non-cluster) neighbors the gist inherited from its sources'
    # action_links, so graph-hop retrieval paths survive demotion.
    links_inherited: int = 0
    # Sources the DB actually archived — may be < len(source_ids) if a member
    # was already archived; 0 means the demotion was aborted (rehearsal guard
    # or race) and the gist was deleted.
    archived: int = 0


@dataclass
class SupersessionOutcome:
    """One newer-note verdict. archived is false when the older note is pinned."""

    newer_id: int
    older_id: int
    archived: bool
    pinned: bool
    note: str = ""


@dataclass
class DreamReport:
    tenant_id: str
    scope: str  # "agent:<id>" or "namespace:<id>"
    # Unique id for this dream() call, threaded into memory_derivations so a
    # gist's provenance can be traced back to the run that produced it
    # (#adr-review, 2026-07-07: audit trail, not a concurrency guarantee).
    run_id: str = ""
    # The dormancy threshold actually used this pass — may differ from
    # config.dormancy_threshold when dormancy_percentile is enabled.
    dormancy_threshold_used: float = 0.0
    candidates_considered: int = 0
    clusters_formed: int = 0
    gists_created: int = 0
    memories_demoted: int = 0
    clusters_rejected_by_gate: int = 0
    # ADR-020 (first repair wave). The demotion budget resolved for this pass
    # (None = unbounded), clusters deferred whole because they would have
    # overflowed it, and young derived rows excluded from candidacy by
    # post-birth immunity.
    demotion_budget: int | None = None
    clusters_skipped_by_budget: int = 0
    gists_immune: int = 0
    # NREM: links copied from a demoted cluster's sources onto its gist.
    links_inherited: int = 0
    # REM: new links discovered between previously-unlinked memories.
    links_added: int = 0
    pairs_judged: int = 0
    # Clusters validated against synthesized (not logged) queries.
    synthetic_gate_uses: int = 0
    # Weak candidates given a bounded replayed_at refresh because the replay
    # gate kept seeing them rank (replay_strengthening flag).
    replay_strengthened: int = 0
    # Same-subject updates judged this pass, independent of dormancy.
    # memories_superseded counts older notes actually soft-archived.
    # supersessions_pinned counts older notes left live because they are pinned.
    supersession_pairs_judged: int = 0
    memories_superseded: int = 0
    supersessions_pinned: int = 0
    supersessions: list[SupersessionOutcome] = field(default_factory=list)
    # Set when the pass never ran: another pass already holds this scope's
    # running lease (start_dream_run returned False). Nothing was written.
    skipped: str | None = None
    clusters: list[ClusterOutcome] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "scope": self.scope,
            "run_id": self.run_id,
            "skipped": self.skipped,
            "dormancy_threshold_used": self.dormancy_threshold_used,
            "candidates_considered": self.candidates_considered,
            "clusters_formed": self.clusters_formed,
            "gists_created": self.gists_created,
            "memories_demoted": self.memories_demoted,
            "clusters_rejected_by_gate": self.clusters_rejected_by_gate,
            "demotion_budget": self.demotion_budget,
            "clusters_skipped_by_budget": self.clusters_skipped_by_budget,
            "gists_immune": self.gists_immune,
            "links_inherited": self.links_inherited,
            "links_added": self.links_added,
            "pairs_judged": self.pairs_judged,
            "synthetic_gate_uses": self.synthetic_gate_uses,
            "replay_strengthened": self.replay_strengthened,
            "supersession_pairs_judged": self.supersession_pairs_judged,
            "memories_superseded": self.memories_superseded,
            "supersessions_pinned": self.supersessions_pinned,
            "supersessions": [asdict(item) for item in self.supersessions],
            # Per-cluster outcomes (gate pass ratios, demotions, inherited
            # links) — recording only. Carried so the dream_runs.report audit
            # column and longitudinal instrumentation (ADR-018 §6) see the
            # ClusterOutcome detail the pass already computed.
            "clusters": [asdict(c) for c in self.clusters],
        }
