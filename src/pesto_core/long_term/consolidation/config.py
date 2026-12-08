"""Tunables for a dream pass (ADR-015 Phase 2).

These govern how aggressively the dreamer consolidates and forgets. They are
deliberately conservative by default — forgetting is irreversible in effect
(dormant rows leave retrieval) even though it is recoverable in storage, so the
gate is strict and per-run caps bound blast radius. Validate ranking behavior
and replay representative query logs before loosening.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DreamConfig:
    # A memory is a consolidation candidate when memory_strength() falls below
    # this. 0.35 ≈ a neutral-salience memory left unretrieved for ~1.5 week
    # half-lives. Never demoted on strength alone — it must also land in a
    # cluster with a validated covering gist. Used verbatim when
    # dormancy_percentile is None, and as the fallback when there aren't enough
    # candidates to trust a percentile (see dormancy_percentile below).
    dormancy_threshold: float = 0.35

    # Adaptive per-tenant cutoff (#adr-review, 2026-07-07): instead of one
    # fixed number for every tenant, flag the bottom `dormancy_percentile`
    # fraction of THIS pass's own strength distribution as weak. None disables
    # this and uses dormancy_threshold unconditionally (the original behavior).
    # e.g. 0.25 = bottom quartile of the tenant's own candidates.
    dormancy_percentile: float | None = None
    # Below this many candidates, a percentile is noise (e.g. 2 memories: the
    # 25th percentile is just picking one of them) — fall back to
    # dormancy_threshold instead of trusting it.
    dormancy_percentile_min_samples: int = 20
    # Absolute strength no percentile may flag past (PR #61 review). A
    # percentile is relative, so on a healthy corpus (everything strong) it
    # would mark the bottom slice dormancy-eligible by construction — gisting
    # memories nobody needs compressed. Relative forgetting may tighten or
    # loosen the cutoff within [0, ceiling]; a memory at or above the ceiling
    # (0.5 ≈ neutral salience within one unrehearsed half-life) is never a
    # candidate regardless of its tenant's distribution.
    dormancy_percentile_ceiling: float = 0.5

    # Half-life used when scoring candidate strength; matches the retrieval
    # default so "weak here" means "weak at retrieval time".
    half_life_hours: float = 168.0

    # A cluster must have at least this many weak members to be worth a gist.
    # A lone weak memory is left to decay (or a future single-memory policy).
    # This is a real hyperparameter, not an arbitrary floor: 2 is the most
    # liberal legal value (below it "consolidation" is just copying a memory
    # with a longer lifespan) but the higher it is, the lossier the
    # compression. Calibrate with a recall-vs-cluster-size curve before
    # raising it (#adr-review, 2026-07-07).
    min_cluster_size: int = 2

    # Replay-validation gate: for each historical query that used to retrieve a
    # source, the new gist must appear within the top `gate_top_k` of a
    # side-effect-free re-ranking (with the sources excluded) or the cluster is
    # NOT demoted. Require this fraction of the sampled queries to pass.
    gate_top_k: int = 5
    gate_min_pass_ratio: float = 0.5
    # Max historical queries sampled per cluster for the gate.
    gate_query_sample: int = 20

    # Gate blind spot (#adr-review, 2026-07-07): the gate only validates
    # against real query_logs history, but the memories nearest dormancy are
    # exactly the ones nobody has searched for — so it was a no-op precisely
    # where it matters most. When a cluster has no history, synthesize
    # plausible queries from the source text itself and validate against
    # those instead of skipping validation.
    synthetic_query_fallback: bool = True
    synthetic_query_count: int = 3

    # Targeted replay-strengthening (ADR-015 Phase 2 step 5): weak candidates
    # the replay gate keeps seeing in surviving top-k get a bounded
    # replayed_at refresh (read at REPLAY_WEIGHT, salience.py) so the next
    # sweep doesn't demote them on age alone. Default OFF per the experiments
    # protocol — strength-economy changes land one at a time, calibrated
    # against representative retrieval workloads before enabling.
    replay_strengthening: bool = False

    # Per-run caps (idle-time politeness + bounded blast radius).
    max_clusters_per_run: int = 20
    candidate_scan_limit: int = 500

    # --- First repair wave (ADR-020): avalanche smoothing + gist retention.
    # All four mechanisms default OFF: their numeric targets lock only after
    # the LIT-056 daily-cadence control baselines land (the current avalanche/
    # echo magnitudes come from the resonant weekly-burst regime and are
    # partly measurement artifacts). Provisional recommended values are
    # recorded in ADR-020; a follow-up flips the defaults once calibrated.

    # Per-pass demotion budget (I3): hard cap on memories archived in one
    # pass. max_clusters_per_run caps cluster COUNT, not memories archived —
    # one pass archived 90 memories in the LIT-052 v2 flight. A cluster whose
    # size would overflow the remaining budget is skipped whole (never
    # partially demoted — the gate validated the cluster, not a subset), so
    # a pass can never exceed the budget. Skipping defers, it does not lose
    # compression: the same total spreads over later passes.
    max_demotions_per_run: int | None = None
    # Same budget as a fraction of the scope's live corpus (e.g. 0.10 = at
    # most 10% of live memories per pass). Floored at min_cluster_size so a
    # tiny corpus can still demote its smallest legal cluster. When both
    # knobs are set the tighter one wins.
    max_demotion_fraction: float | None = None

    # Dormancy-threshold jitter (I3 de-synchronization): each memory's
    # candidacy is judged against threshold × (1 ± dormancy_jitter), the
    # factor hashed deterministically from the row id (salience.py::
    # dormancy_jitter_factor). Memories added the same day then cross the
    # threshold on different passes instead of as one avalanche — the
    # cache-stampede TTL-jitter fix applied to forgetting. 0 disables.
    dormancy_jitter: float = 0.0

    # Gist retention class (I4): derived rows (provenance source_type =
    # "derived") decay on half_life_hours × this multiplier in CANDIDACY
    # scoring only — retrieval decay is untouched, so the divergence is
    # conservative (the sweep retains at least what recall-rank implies;
    # same direction as the ADR-017 confidence rule). Gists cover exactly
    # the questions nobody asks, so their clocks never reset; without this
    # 75–82% get recompressed by week 12. 1.0 disables.
    gist_half_life_multiplier: float = 1.0
    # Alternative/complementary I4 mechanism: a derived row is exempt from
    # candidacy for this many (base) half-lives after creation. Directly
    # disarms the birth-synchronized gist-echo cohort at the ~2-half-life
    # period. 0 disables.
    gist_immunity_half_lives: float = 0.0

    # REM phase: distant-pair link discovery. Candidates are two-hop pairs
    # (A—B and B—C linked, but A—C not) — the "linked-to-linked but not directly
    # linked" recombination the ADR names, computed from the link graph with no
    # extra embedding work. The LLM judges each; a YES inserts an A—C link.
    rem_enabled: bool = True
    rem_max_pairs: int = 30

    # Same-subject updates. Runs on live memories of any age, before NREM.
    # Each judged pair shares a linking tag. The model returns JSON
    # {"update": true|false}. A true verdict soft-archives the older note
    # and records supersedes. Pinned notes are reported and left live.
    supersession_enabled: bool = True
    supersession_max_pairs: int = 20

    def __post_init__(self) -> None:
        if not 0.0 < self.dormancy_threshold < 1.0:
            raise ValueError("dormancy_threshold must be in (0, 1)")
        if self.dormancy_percentile is not None and not (
            0.0 < self.dormancy_percentile < 1.0
        ):
            raise ValueError("dormancy_percentile must be in (0, 1) or None")
        if self.dormancy_percentile is not None and not (
            self.dormancy_threshold <= self.dormancy_percentile_ceiling <= 1.0
        ):
            # The ceiling only bounds percentile-mode flagging; with the mode
            # off it is unused and must not veto a valid fixed threshold.
            raise ValueError(
                "dormancy_percentile_ceiling must be in [dormancy_threshold, 1]"
            )
        if not 0.0 < self.gate_min_pass_ratio <= 1.0:
            raise ValueError("gate_min_pass_ratio must be in (0, 1]")
        if self.min_cluster_size < 2:
            # Below 2, "consolidation" is copying one memory with a reset
            # lifespan (#adr-review, 2026-07-07) — never legal.
            raise ValueError("min_cluster_size must be >= 2")
        if self.half_life_hours <= 0:
            raise ValueError("half_life_hours must be positive")
        if (
            self.max_demotions_per_run is not None
            and self.max_demotions_per_run < self.min_cluster_size
        ):
            # A budget below the smallest legal cluster can never admit a
            # demotion — that's "consolidation disabled", spelled confusingly.
            raise ValueError(
                "max_demotions_per_run must be >= min_cluster_size or None"
            )
        if self.max_demotion_fraction is not None and not (
            0.0 < self.max_demotion_fraction <= 1.0
        ):
            raise ValueError("max_demotion_fraction must be in (0, 1] or None")
        if not 0.0 <= self.dormancy_jitter < 1.0:
            raise ValueError("dormancy_jitter must be in [0, 1)")
        if self.gist_half_life_multiplier < 1.0:
            # The retention class may only slow derived-row decay. Below 1.0
            # gists would decay FASTER than their sources — the opposite of
            # ADR-020's conservative-direction contract.
            raise ValueError("gist_half_life_multiplier must be >= 1.0")
        if self.gist_immunity_half_lives < 0.0:
            raise ValueError("gist_immunity_half_lives must be >= 0")
        if self.supersession_max_pairs < 0:
            raise ValueError("supersession_max_pairs must be >= 0")
