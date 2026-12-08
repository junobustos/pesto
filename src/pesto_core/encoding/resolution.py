"""Post-extraction value resolution: converge stored values on meaning (LIT-043).

RF extraction is pinned (temperature 0, structured output) but still wobbles
at paraphrase level — "customers" one roll, "enterprise customers" the next.
This module makes the WRITE path converge: before a memory's values are
embedded and persisted, each resolvable value is compared against the values
already stored in the same domain and scope, and adopts the stored spelling
when similarity clears a per-domain threshold. The stored corpus itself is
the dictionary — first spelling seen becomes the anchor; later paraphrases
snap to it (leader clustering: anchors never move, so no drift chains).

Because two-hop links form on exact string equality, snapping to the stored
string is also what makes linking fire for paraphrases — canonicalization
and better linking are the same change.

Snapping is guarded against modifier flips (LIT-047): a candidate that
*substitutes* a token against the stored spelling ("staging deploy" vs
"production deploy") never snaps, no matter how close the embeddings are —
phrases that contrast within one slot embed close *because* they contrast.
Qualifier addition/drop ("customers" vs "enterprise customers") stays
mergeable; see ``modifier_flip``.

Not caching: nothing is memoized. Identical *meaning* converges; identical
input is irrelevant. See LIT-043 for the explicit scope exclusion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from ..embed import Embedder
from ..reference_frame.markers import reserved_marker_conflict

if TYPE_CHECKING:
    from ..long_term.memory import LongTermMemory

# Master switch (tests/probes monkeypatch this; no env vars in core).
RESOLUTION_ENABLED = True


@dataclass(frozen=True)
class ResolutionEvent:
    """One snap decision, as observed (ADR-018 §8 — recording only).

    ``raw_value`` is the normalized value entering the snap decision;
    ``resolved_value`` is what will be embedded and persisted. ``minted`` is
    True when no stored spelling was adopted — the value enters the corpus
    as new vocabulary — and False when it resolved to an existing one
    (including an exact match of a stored spelling). ``guard_vetoed`` is
    True when similarity cleared the threshold but the modifier-flip guard
    (LIT-047) blocked adoption — such values mint.
    """

    domain: str
    raw_value: str
    resolved_value: str
    minted: bool
    nearest_value: str | None
    similarity: float | None
    guard_vetoed: bool = False


# Observability seam (ADR-018 §8): when set, receives a ResolutionEvent per
# value that reaches a snap decision. Recording only — installing a sink must
# never change what resolution decides. Harness/probe code installs it
# (monkeypatch pattern, like RESOLUTION_ENABLED); production never sets it.
RESOLUTION_EVENT_SINK: Callable[[ResolutionEvent], None] | None = None

# Per-domain snap thresholds. Only listed domains resolve; others pass
# through untouched. 0.70 is the historically calibrated entity threshold
# (identity should be near-literal) and sits safely above
# the ~0.5 zone where word-form-sharing strings false-match (see the
# category-vs-instance caution in long_term/_utils.py).
RESOLUTION_THRESHOLDS: dict[str, float] = {
    "entities": 0.70,
    "constraints": 0.70,
}

# Open-vocabulary domains that get light normalization (whitespace collapse,
# surrounding quotes, trailing punctuation). No lowercasing — proper nouns
# stay pretty and stored forms are user-visible via /trace.
NORMALIZED_DOMAINS = ("goals", "entities", "emotional_valence", "constraints")

_WHITESPACE_RE = re.compile(r"\s+")
_SURROUNDING_QUOTES = "\"'“”‘’"


def normalize_value(value: str) -> str:
    """Light, case-preserving normalization of one RF value (pure)."""
    v = _WHITESPACE_RE.sub(" ", value).strip()
    v = v.strip(_SURROUNDING_QUOTES)
    v = v.rstrip(".,;")
    return v.strip()


# Tokens at or below this length never plural-fold ("its", "as" stay whole).
_PLURAL_MIN_STEM = 3


def _fold_token(token: str) -> str:
    """Fold trivial plural inflection so "customer"/"customers" compare equal."""
    if token.endswith("s") and len(token) > _PLURAL_MIN_STEM:
        return token[:-1]
    return token


def modifier_flip(value: str, stored: str) -> bool:
    """True when two phrases differ by a token substitution (LIT-047, pure).

    Shape test on casefolded, plural-folded whitespace tokens: the phrases
    share at least one token AND each side has a token the other lacks —
    "staging deploy" vs "production deploy". Qualifier addition or drop
    ("customers" vs "enterprise customers", "the customers" vs "customers")
    is one-sided and is not a flip; fully disjoint phrases ("customers" vs
    "clients") share no anchor and are left to the similarity threshold.

    Deliberately lexical, not embedding-based: measured MiniLM cosines show
    substituted modifiers embed close *because* they contrast within one
    slot (Q3/Q4 0.789, frontend/backend 0.815, v1/v2 0.836 — all above the
    synonym pair big/large 0.807), so a token-similarity threshold would
    pass the worst flips while vetoing real synonyms. See ADR-014 for the
    design tradeoff; the original private experiment is not distributed.
    """
    a = {_fold_token(t) for t in value.casefold().split()}
    b = {_fold_token(t) for t in stored.casefold().split()}
    return bool(a & b) and bool(a - b) and bool(b - a)


def snap_values(
    domain: str,
    values: list[str],
    nearest: list[tuple[str, float] | None],
    *,
    record: Callable[[ResolutionEvent], None] | None = None,
) -> list[str]:
    """Apply snap decisions for one domain (pure).

    nearest is aligned with values: the closest stored (value, similarity)
    in scope, or None when the scope has no rows. A value snaps when its
    domain has a threshold, similarity >= threshold, and the pair is not a
    modifier flip (LIT-047 — see ``modifier_flip``). Post-snap duplicates
    collapse to the first occurrence, order preserved.

    ``record``, when given, receives one ResolutionEvent per value in a
    resolvable domain (ADR-018 §8). It observes the decision already made —
    it must never influence it.
    """
    threshold = RESOLUTION_THRESHOLDS.get(domain)
    out: list[str] = []
    for value, hit in zip(values, nearest):
        final = value
        snapped = False
        vetoed = False
        if threshold is not None and hit is not None:
            stored, similarity = hit
            if similarity >= threshold:
                # The work and identity markers are exact cluster keys.
                # "job" must not adopt "job offer", or the reverse.
                vetoed = reserved_marker_conflict(value, stored) or modifier_flip(
                    value, stored
                )
                if not vetoed:
                    final = stored
                    snapped = True
        if record is not None and threshold is not None:
            record(
                ResolutionEvent(
                    domain=domain,
                    raw_value=value,
                    resolved_value=final,
                    minted=not snapped,
                    nearest_value=hit[0] if hit is not None else None,
                    similarity=hit[1] if hit is not None else None,
                    guard_vetoed=vetoed,
                )
            )
        if final not in out:
            out.append(final)
    return out


async def resolve_reference_frame(
    reference_frame: dict,
    long_term_memory: "LongTermMemory",
    embedder: Embedder,
    *,
    namespace_id: str | None = None,
) -> dict:
    """Normalize + resolve an RF dict against the stored corpus.

    No-store mode (and RESOLUTION_ENABLED=False) passes the frame through
    unchanged. Scoping matches every read query: namespace set -> namespace
    scope; else the owning agent's private scope.
    """
    if not RESOLUTION_ENABLED:
        return reference_frame
    store = getattr(long_term_memory, "store", None)
    if store is None:
        return reference_frame

    resolved = dict(reference_frame)
    for domain in NORMALIZED_DOMAINS:
        values = resolved.get(domain)
        if isinstance(values, list):
            normed = [normalize_value(str(v)) for v in values if v is not None]
            resolved[domain] = [v for v in normed if v]

    candidates: list[tuple[str, str]] = [
        (domain, value)
        for domain in RESOLUTION_THRESHOLDS
        for value in (resolved.get(domain) or [])
    ]
    if not candidates:
        return resolved

    vectors = await embedder.embed_batch([value for _, value in candidates])
    effective_agent_id = None if namespace_id is not None else long_term_memory.agent_id
    nearest_by_domain: dict[str, list[tuple[str, float] | None]] = {
        domain: [] for domain in RESOLUTION_THRESHOLDS
    }
    for (domain, _value), vector in zip(candidates, vectors):
        hit = await store.get_nearest_domain_value(
            long_term_memory.tenant_id,
            domain,
            list(vector),
            agent_id=effective_agent_id,
            namespace_id=namespace_id,
        )
        nearest_by_domain[domain].append(hit)

    for domain in RESOLUTION_THRESHOLDS:
        values = resolved.get(domain) or []
        if values:
            resolved[domain] = snap_values(
                domain,
                values,
                nearest_by_domain[domain],
                # Read at call time so probes/harnesses can install a sink by
                # setting the module attribute (same pattern as
                # RESOLUTION_ENABLED).
                record=RESOLUTION_EVENT_SINK,
            )
    return resolved
