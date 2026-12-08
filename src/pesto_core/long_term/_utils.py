"""Shared utilities for the long_term package."""

from __future__ import annotations

from ..reference_frame.schemas import DOMAINS

# temporal_scope is a closed 3-value vocabulary (past/present/future), so a
# scope match carries far less information than a goal or entity match — a
# third of any realistic corpus matches "past" at cosine 1.0. Counting its
# values at full weight let temporal votes drown out content votes (found by
# the retrieval evals); discounting keeps scope as a tie-breaker.
TEMPORAL_VALUE_WEIGHT = 0.25

# When a query also names a goal, entity, or constraint, feeling is a small
# extra vote, not the reason two memories are the same. A query that is
# only a feeling (searching for "positive") keeps the weight query_domain_weights
# assigned, so those memories still rank. Valence never creates action_links.
VALENCE_MIXED_QUERY_CAP = 0.15
_LINKING_WEIGHT_DOMAINS = ("goals", "entities", "constraints")

# NOTE (stage 1.5, 2026-07-10, reverted): boosting the constraints weight for
# blocker queries does NOT fix Q3 and regresses Q4 in a paired replay. Root
# cause is embedding-space, not weighting: an abstract query value like
# "technical blockers" lands at cosine ~0.5 to "revenue blockage" (shared
# word form) but ~0.0-0.17 to concrete blocker instances like "legacy
# microservice dependency" — category phrases don't embed near their
# instances, so a bigger constraints vote goes to the wrong memories. See
# results-archive/stage15-constraints-trigger-REVERTED/.


def query_domain_weights(query_rf: dict) -> dict[str, float]:
    """Derive domain weights from query RF content density.

    More values in a domain -> higher weight for that domain; temporal values
    count at TEMPORAL_VALUE_WEIGHT.
    Returns weights for the 4 DOMAINS only (no 'field' key).
    Falls back to uniform weights when the query RF is empty.
    """
    raw: dict[str, float] = {}
    for domain in DOMAINS:
        vals = query_rf.get(domain) or []
        if not isinstance(vals, list):
            vals = [vals]
        count = float(len([v for v in vals if v is not None and str(v).strip()]))
        if domain == "temporal_scope":
            count *= TEMPORAL_VALUE_WEIGHT
        raw[domain] = count
    total = sum(raw.values())
    if total <= 0:
        uniform = 1.0 / len(DOMAINS)
        return {d: uniform for d in DOMAINS}
    return {k: v / total for k, v in raw.items()}


def apply_valence_weight_cap(weights: dict[str, float]) -> dict[str, float]:
    """Cap emotional_valence when the query also has a linking-domain term.

    Feeling-only queries are unchanged, so a search for "positive" still
    finds memories whose valence is positive. Mixed queries keep valence
    at or below VALENCE_MIXED_QUERY_CAP and renormalize the other weights.
    """
    valence = float(weights.get("emotional_valence") or 0.0)
    linking = sum(
        float(weights.get(domain) or 0.0) for domain in _LINKING_WEIGHT_DOMAINS
    )
    if valence <= 0.0 or linking <= 0.0 or valence <= VALENCE_MIXED_QUERY_CAP:
        return dict(weights)
    others = {
        domain: float(value)
        for domain, value in weights.items()
        if domain != "emotional_valence"
    }
    other_total = sum(others.values())
    if other_total <= 0.0:
        return dict(weights)
    scale = (1.0 - VALENCE_MIXED_QUERY_CAP) / other_total
    capped = {domain: value * scale for domain, value in others.items()}
    capped["emotional_valence"] = VALENCE_MIXED_QUERY_CAP
    return capped


def mean_vector(vectors: list[list[float]]) -> list[float] | None:
    """Component-wise mean of vectors. Returns None if empty or dimension mismatch."""
    if not vectors:
        return None
    n = len(vectors[0])
    if any(len(v) != n for v in vectors):
        return None
    return [sum(v[i] for v in vectors) / len(vectors) for i in range(n)]
