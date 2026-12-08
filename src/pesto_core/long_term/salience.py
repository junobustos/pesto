"""Salience scoring: intrinsic importance and rehearsal strengthening."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from hashlib import sha256

# How much intrinsic salience affects retrieval score.
# Centered at 0.5: memories with salience > 0.5 get boosted, < 0.5 dampened.
# Calibrated against the golden retrieval evals: at 0.3 the ±15% swing let
# RF-rich memories outrank exact entity/goal matches in near-ties; 0.1
# keeps salience as a tie-breaker without overriding relevance.
SALIENCE_ALPHA = 0.1

# How much retrieval history (rehearsal) affects score.
# Uses log1p for diminishing returns — first retrievals matter most.
REHEARSAL_ALPHA = 0.1

# How much a dream-replay refresh counts relative to real rehearsal (ADR-015
# Phase 2 step 5). A replayed_at refresh holds a memory's decay at no more
# than this fraction of fresh — it can slow the slide toward dormancy, but
# dream traffic never counts at full rehearsal weight and never makes a
# memory look genuinely rehearsed.
REPLAY_WEIGHT = 0.5

# Neutral salience for new memories (multiplier = 1.0).
DEFAULT_SALIENCE = 0.5

# How much epistemic confidence (ADR-017) affects retrieval score.
# Same neutral-at-default bounded pattern as SALIENCE_ALPHA, same starting
# value and for the same reason: confidence is caller-asserted metadata and
# must break near-ties, never outrank actual relevance. Max swing ±5%.
# Changes require ranking regression tests and representative query validation.
CONFIDENCE_ALPHA = 0.1

# Evidence-count → confidence conversion constant (NARS c = n/(n+k), k=1).
# k=1 gives the deliberate identity n=1 → c=0.5 → c_mult=1.0: a single
# uncorroborated observation is exactly neutral, so the scalar and count
# representations agree at the default. Validate changes like CONFIDENCE_ALPHA.
EVIDENCE_K = 1

# Neutral confidence (multiplier = 1.0); the center of the c_mult swing.
DEFAULT_CONFIDENCE = 0.5


def effective_confidence(
    confidence: float | None,
    evidence_count: int | None,
) -> float | None:
    """Resolve the two confidence representations to one scalar (ADR-017).

    Explicit confidence wins (it is the override); otherwise evidence_count
    derives c = n/(n + EVIDENCE_K) — corroboration with diminishing returns,
    never reaching 1.0. Returns None when neither is supplied (→ neutral).

    Resolution happens at read/score time from raw stored fields so
    EVIDENCE_K can be retuned without rewriting rows.
    """
    if confidence is not None:
        return confidence
    if evidence_count is not None:
        return evidence_count / (evidence_count + EVIDENCE_K)
    return None


def resolve_confidence(provenance: dict | None) -> float | None:
    """Effective confidence from a raw provenance JSONB/node-attr dict.

    Tolerant reader for the open payload: absent dict, absent keys, or a
    provenance that makes no confidence claim all resolve to None (neutral).
    """
    if not provenance:
        return None
    return effective_confidence(
        provenance.get("confidence"), provenance.get("evidence_count")
    )


def confidence_multiplier(confidence: float | None) -> float:
    """Bounded neutral-at-default confidence multiplier (ADR-017).

    confidence=None or 0.5 → 1.0 (neutral); extremes → 1 ± CONFIDENCE_ALPHA/2.
    """
    if confidence is None:
        return 1.0
    return 1.0 + CONFIDENCE_ALPHA * (confidence - DEFAULT_CONFIDENCE)


def combine_evidence(provenances: list[dict | None]) -> int:
    """Dedup-by-source evidence combination for consolidation gists (ADR-017).

    Distinct sources corroborate (sum across source_id groups); repetition
    from one source does not (max within a group). Every parent without a
    source_id — provenance-less memories AND prior gists — shares ONE
    unattributed group, because independence cannot be established for them.
    This is the anti-poisoning guard: one source (or one lineage) repeating a
    claim N times yields evidence 1, never N. A parent with no evidence_count
    counts as a single observation (n=1); parents' explicit scalar
    confidences deliberately do NOT propagate (no principled scalar
    combination rule — the provenance-semiring follow-up).

    Returns at least 1 (a gist always summarizes something).
    """
    by_source: dict[str | None, int] = {}
    for prov in provenances:
        prov = prov or {}
        source_id = prov.get("source_id")
        n = prov.get("evidence_count") or 1
        by_source[source_id] = max(by_source.get(source_id, 0), n)
    return max(sum(by_source.values()), 1)


def compute_salience(reference_frame: dict) -> float:
    """Intrinsic salience from reference frame properties.

    Returns a score in [0.1, 1.0] based on:
    - Emotional intensity (more valence tags = more salient)   — up to 0.4
    - Goal relevance (explicit goals = more salient)           — up to 0.3
    - Entity richness (complex events with many entities)      — up to 0.2
    - Temporal specificity (concrete time references)           — up to 0.1

    Component caps sum to 1.0. Floor at 0.1 so even mundane memories
    have nonzero salience.

    constraints is intentionally NOT a component: adding a term would
    rebalance salience for every memory (the caps sum to 1.0), which is a
    separate ranking change to make — and benchmark — on its own.
    """
    score = 0.0
    emotional = reference_frame.get("emotional_valence") or []
    goals = reference_frame.get("goals") or []
    entities = reference_frame.get("entities") or []
    temporal = reference_frame.get("temporal_scope") or []
    score += min(len(emotional) / 2.0, 0.4)
    score += min(len(goals) / 3.0, 0.3)
    score += min(len(entities) / 5.0, 0.2)
    score += min(len(temporal) / 2.0, 0.1)
    return max(min(score, 1.0), 0.1)


def salience_multiplier(
    salience: float,
    retrieval_count: int,
) -> float:
    """Combined salience + rehearsal multiplier for a retrieval score.

    salience=0.5, retrieval_count=0 → multiplier of 1.0 (neutral).
    """
    s_mult = 1.0 + SALIENCE_ALPHA * (salience - DEFAULT_SALIENCE)
    r_mult = 1.0 + REHEARSAL_ALPHA * math.log1p(retrieval_count)
    return s_mult * r_mult


def dormancy_jitter_factor(action_id: int, amplitude: float) -> float:
    """Deterministic per-memory dormancy-threshold jitter (ADR-020, I3).

    Maps a row id to a factor in [1 - amplitude, 1 + amplitude], uniform-ish
    and stable across passes and processes (sha256, not hash() — no
    PYTHONHASHSEED dependence). The dreamer multiplies its pass threshold by
    this factor per memory, so a same-day cohort crosses into candidacy
    spread over ~log2((1+a)/(1-a)) half-lives instead of in one avalanche —
    the cache-stampede TTL-jitter fix applied to forgetting. The factor is a
    property of the row alone: a memory's effective threshold never changes
    between passes, so jitter staggers cohorts without making candidacy
    flicker. amplitude <= 0 → exactly 1.0 (off).
    """
    if amplitude <= 0.0:
        return 1.0
    digest = sha256(str(action_id).encode()).digest()
    unit = int.from_bytes(digest[:8], "big") / 2.0**64  # [0, 1)
    return 1.0 + amplitude * (2.0 * unit - 1.0)


def decay_basis(
    created_at: datetime | None,
    last_retrieved_at: datetime | None = None,
) -> datetime | None:
    """The timestamp a memory's age is measured from.

    Rehearsal-aware (ADR-015 Phase 1): a memory that was retrieved recently is
    "younger" than its creation time suggests — retrieval refreshes the
    forgetting curve (spaced-repetition semantics). We age from the most recent
    of {created_at, last_retrieved_at}. Returns None only when both are None.
    """
    if created_at is None:
        return last_retrieved_at
    if last_retrieved_at is None:
        return created_at
    return max(created_at, last_retrieved_at)


def temporal_decay(
    created_at: datetime | None,
    now: datetime | None = None,
    half_life_hours: float | None = 168.0,
    last_retrieved_at: datetime | None = None,
) -> float:
    """Exponential decay multiplier based on memory age.

    Age is measured from the rehearsal-aware basis (see decay_basis): the later
    of creation and last retrieval, so a frequently-recalled old memory does not
    decay like an abandoned one.

    Returns 1.0 (no effect) when decay is disabled (half_life_hours=None),
    the basis is missing, or age is negative (clock skew — clamped to 0).
    Default half-life of 168 hours (1 week): a memory whose basis is 1 week ago
    scores at 0.5x relative to a just-created memory of equal salience.
    """
    basis = decay_basis(created_at, last_retrieved_at)
    if half_life_hours is None or basis is None:
        return 1.0
    _now = now if now is not None else datetime.now(UTC)
    age_hours = max(0.0, (_now - basis).total_seconds() / 3600)
    return 2.0 ** (-age_hours / half_life_hours)


def memory_strength(
    salience: float,
    retrieval_count: int,
    created_at: datetime | None,
    last_retrieved_at: datetime | None = None,
    *,
    replayed_at: datetime | None = None,
    now: datetime | None = None,
    half_life_hours: float | None = 168.0,
    pinned: bool = False,
) -> float:
    """A memory's current retrievability strength (ADR-015 Phase 1).

    The usage-only scalar shared by retrieval scoring and the dormancy sweep:

        strength = salience_multiplier(salience, retrieval_count)
                   * temporal_decay(basis, half_life)

    Every input is system-observed or system-computed: salience derived at
    encode, observed rehearsal, observed age. Epistemic confidence (ADR-017,
    as amended in the 2026-07-14 PR #73 review) is deliberately NOT an input —
    it is a caller-asserted claim, applied as a bounded read-time multiplier
    at the retrieval sites only, and must never buy or lose durability in the
    forgetting sweep. The sweep ranks by this scalar alone; retrieval ranks by
    this scalar times ``confidence_multiplier``. Sweep/retrieval divergences
    are permitted only in the conservative direction (the sweep retains at
    least what recall-rank implies). Two exist: the confidence multiplier
    above (ADR-017), and the gist retention class (ADR-020) — the sweep
    scores derived rows on a longer half-life / post-birth immunity via the
    dreamer's ``candidate_strength``, while retrieval decays them normally.

    Factored out of retrieval's step 4a so the forgetting sweep can rank
    memories by the same usage quantity that governs recall.
    A just-created memory with neutral salience and no rehearsal scores ~1.0;
    strength falls toward 0 as a memory ages without being retrieved.

    A dream-replay refresh (``replayed_at``, ADR-015 Phase 2 step 5)
    contributes a second decay term discounted by REPLAY_WEIGHT; the stronger
    of the two applies, so replay can only slow decay, never lower strength
    and never match real rehearsal.

    ``pinned`` memories skip the decay term entirely (it is 1.0). Intrinsic
    salience and rehearsal still apply; age does not fade a pinned row.
    Unpinning clears the flag and the next score uses ordinary decay.
    """
    if pinned:
        decay = 1.0
    else:
        decay = temporal_decay(
            created_at,
            now=now,
            half_life_hours=half_life_hours,
            last_retrieved_at=last_retrieved_at,
        )
    if not pinned and replayed_at is not None:
        decay = max(
            decay,
            REPLAY_WEIGHT
            * temporal_decay(replayed_at, now=now, half_life_hours=half_life_hours),
        )
    return salience_multiplier(salience, retrieval_count) * decay
