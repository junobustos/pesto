"""Tests for salience computation and multiplier."""

from datetime import UTC, datetime, timedelta

import pytest

from pesto_core.long_term.salience import (
    CONFIDENCE_ALPHA,
    DEFAULT_SALIENCE,
    EVIDENCE_K,
    REPLAY_WEIGHT,
    combine_evidence,
    compute_salience,
    confidence_multiplier,
    decay_basis,
    effective_confidence,
    memory_strength,
    resolve_confidence,
    salience_multiplier,
    temporal_decay,
)


class TestComputeSalience:
    def test_empty_rf_returns_floor(self) -> None:
        rf = {"goals": [], "entities": [], "emotional_valence": []}
        assert compute_salience(rf) == 0.1

    def test_emotional_memory_scores_high(self) -> None:
        rf = {
            "goals": ["survive"],
            "entities": ["bear"],
            "emotional_valence": ["terrified", "panicked"],
        }
        score = compute_salience(rf)
        assert score > 0.5

    def test_mundane_memory_scores_low(self) -> None:
        rf = {
            "goals": [],
            "entities": ["email"],
            "emotional_valence": [],
        }
        score = compute_salience(rf)
        assert score < 0.3

    def test_maxed_rf_reaches_one(self) -> None:
        rf = {
            "goals": ["a", "b", "c", "d", "e"],
            "entities": ["a", "b", "c", "d", "e", "f", "g"],
            "emotional_valence": ["a", "b", "c", "d"],
            "temporal_scope": ["a", "b", "c"],
        }
        assert compute_salience(rf) == pytest.approx(1.0)

    def test_missing_keys_treated_as_empty(self) -> None:
        assert compute_salience({}) == 0.1

    def test_none_values_treated_as_empty(self) -> None:
        rf = {"goals": None, "entities": None, "emotional_valence": None}
        assert compute_salience(rf) == 0.1


class TestSalienceMultiplier:
    def test_neutral_returns_one(self) -> None:
        assert salience_multiplier(DEFAULT_SALIENCE, 0) == 1.0

    def test_high_salience_boosts(self) -> None:
        assert salience_multiplier(1.0, 0) > 1.0

    def test_low_salience_dampens(self) -> None:
        assert salience_multiplier(0.0, 0) < 1.0

    def test_rehearsal_boosts(self) -> None:
        base = salience_multiplier(0.5, 0)
        rehearsed = salience_multiplier(0.5, 10)
        assert rehearsed > base

    def test_diminishing_returns(self) -> None:
        """Going from 10→20 retrievals should boost less than 0→10."""
        m0 = salience_multiplier(0.5, 0)
        m10 = salience_multiplier(0.5, 10)
        m20 = salience_multiplier(0.5, 20)
        boost_first = m10 - m0
        boost_second = m20 - m10
        assert boost_first > boost_second


class TestTemporalDecay:
    _now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def test_just_created_returns_one(self) -> None:
        created_at = self._now
        assert temporal_decay(created_at, now=self._now) == pytest.approx(1.0)

    def test_one_half_life_returns_half(self) -> None:
        created_at = self._now - timedelta(hours=168)
        result = temporal_decay(created_at, now=self._now, half_life_hours=168.0)
        assert result == pytest.approx(0.5)

    def test_decay_is_monotonic(self) -> None:
        recent = temporal_decay(self._now - timedelta(hours=24), now=self._now)
        older = temporal_decay(self._now - timedelta(hours=336), now=self._now)
        assert recent > older

    def test_disabled_returns_one(self) -> None:
        created_at = self._now - timedelta(days=365)
        assert temporal_decay(created_at, now=self._now, half_life_hours=None) == 1.0

    def test_none_created_at_returns_one(self) -> None:
        assert temporal_decay(None, now=self._now) == 1.0

    def test_future_timestamp_returns_one(self) -> None:
        future = self._now + timedelta(hours=48)
        assert temporal_decay(future, now=self._now) == pytest.approx(1.0)

    def test_injectable_now_is_deterministic(self) -> None:
        created_at = self._now - timedelta(hours=84)
        r1 = temporal_decay(created_at, now=self._now)
        r2 = temporal_decay(created_at, now=self._now)
        assert r1 == r2


class TestConstraintsExcludedFromSalience:
    """constraints is intentionally NOT a salience component (would rebalance
    all ranking; tracked as a follow-up)."""

    def test_constraints_do_not_affect_salience(self) -> None:
        base = {
            "goals": ["ship"],
            "entities": ["api"],
            "emotional_valence": [],
            "temporal_scope": ["present"],
        }
        with_constraints = {**base, "constraints": ["legacy dependency", "review lag"]}
        assert compute_salience(with_constraints) == compute_salience(base)


class TestDecayBasis:
    _now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def test_both_none_returns_none(self) -> None:
        assert decay_basis(None, None) is None

    def test_created_only(self) -> None:
        created = self._now - timedelta(hours=10)
        assert decay_basis(created, None) == created

    def test_last_retrieved_only(self) -> None:
        retrieved = self._now - timedelta(hours=3)
        assert decay_basis(None, retrieved) == retrieved

    def test_picks_more_recent_of_the_two(self) -> None:
        created = self._now - timedelta(hours=100)
        retrieved = self._now - timedelta(hours=2)
        assert decay_basis(created, retrieved) == retrieved
        # order-independent: creation after a stale retrieval still wins
        assert decay_basis(retrieved, created) == retrieved


class TestRehearsalAwareDecay:
    _now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def test_recent_retrieval_refreshes_curve(self) -> None:
        """An old memory retrieved recently decays like a young one."""
        created = self._now - timedelta(hours=168 * 4)  # 4 half-lives old
        just_retrieved = self._now
        decayed = temporal_decay(
            created, now=self._now, last_retrieved_at=just_retrieved
        )
        assert decayed == pytest.approx(1.0)

    def test_pinned_memory_does_not_decay(self) -> None:
        """A pin skips the age penalty. Unpinning restores it."""
        created = self._now - timedelta(hours=168 * 4)
        faded = memory_strength(0.5, 0, created, now=self._now)
        held = memory_strength(0.5, 0, created, now=self._now, pinned=True)
        assert faded < 0.2
        assert held == pytest.approx(1.0)
        assert memory_strength(0.2, 0, created, now=self._now, pinned=True) == (
            pytest.approx(memory_strength(0.2, 0, self._now, now=self._now))
        )

    def test_stale_retrieval_does_not_help(self) -> None:
        """A retrieval older than creation never worsens decay."""
        created = self._now - timedelta(hours=168)
        stale = self._now - timedelta(hours=168 * 3)
        assert temporal_decay(
            created, now=self._now, last_retrieved_at=stale
        ) == pytest.approx(0.5)

    def test_none_retrieval_matches_created_basis(self) -> None:
        created = self._now - timedelta(hours=168)
        assert temporal_decay(created, now=self._now) == temporal_decay(
            created, now=self._now, last_retrieved_at=None
        )


class TestMemoryStrength:
    _now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def test_neutral_new_memory_is_about_one(self) -> None:
        s = memory_strength(DEFAULT_SALIENCE, 0, self._now, now=self._now)
        assert s == pytest.approx(1.0)

    def test_strength_falls_as_memory_ages_unretrieved(self) -> None:
        created = self._now - timedelta(hours=168)
        aged = memory_strength(DEFAULT_SALIENCE, 0, created, now=self._now)
        fresh = memory_strength(DEFAULT_SALIENCE, 0, self._now, now=self._now)
        assert aged < fresh
        assert aged == pytest.approx(0.5)

    def test_rehearsal_raises_strength_vs_identical_unrehearsed(self) -> None:
        created = self._now - timedelta(hours=168)
        rehearsed = memory_strength(
            DEFAULT_SALIENCE, 5, created, self._now, now=self._now
        )
        forgotten = memory_strength(DEFAULT_SALIENCE, 0, created, now=self._now)
        assert rehearsed > forgotten

    def test_higher_salience_yields_higher_strength(self) -> None:
        hi = memory_strength(0.9, 0, self._now, now=self._now)
        lo = memory_strength(0.2, 0, self._now, now=self._now)
        assert hi > lo


class TestReplayStrengthening:
    """ADR-015 Phase 2 step 5: a replayed_at refresh is bounded by
    REPLAY_WEIGHT — it slows decay but never matches real rehearsal and never
    lowers strength."""

    _now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def test_replay_holds_decay_at_replay_weight(self) -> None:
        created = self._now - timedelta(hours=168 * 3)  # decayed to 0.125
        plain = memory_strength(DEFAULT_SALIENCE, 0, created, now=self._now)
        replayed = memory_strength(
            DEFAULT_SALIENCE, 0, created, replayed_at=self._now, now=self._now
        )
        assert plain == pytest.approx(0.125)
        assert replayed == pytest.approx(REPLAY_WEIGHT)

    def test_replay_never_beats_real_rehearsal(self) -> None:
        created = self._now - timedelta(hours=168 * 3)
        retrieved = memory_strength(
            DEFAULT_SALIENCE, 0, created, self._now, now=self._now
        )
        replayed = memory_strength(
            DEFAULT_SALIENCE, 0, created, replayed_at=self._now, now=self._now
        )
        assert replayed < retrieved

    def test_replay_never_lowers_strength(self) -> None:
        # Fresh memory with an old replay stamp: the real basis wins.
        old_replay = self._now - timedelta(hours=168 * 5)
        fresh = memory_strength(DEFAULT_SALIENCE, 0, self._now, now=self._now)
        with_replay = memory_strength(
            DEFAULT_SALIENCE, 0, self._now, replayed_at=old_replay, now=self._now
        )
        assert with_replay == pytest.approx(fresh)

    def test_replay_stamp_decays_too(self) -> None:
        created = self._now - timedelta(hours=168 * 5)
        replayed_recent = memory_strength(
            DEFAULT_SALIENCE, 0, created, replayed_at=self._now, now=self._now
        )
        replayed_stale = memory_strength(
            DEFAULT_SALIENCE,
            0,
            created,
            replayed_at=self._now - timedelta(hours=168),
            now=self._now,
        )
        assert replayed_stale < replayed_recent


class TestEffectiveConfidence:
    """ADR-017: two confidence representations resolved to one scalar."""

    def test_both_absent_is_none(self) -> None:
        assert effective_confidence(None, None) is None

    def test_explicit_scalar_passes_through(self) -> None:
        assert effective_confidence(0.3, None) == 0.3

    def test_evidence_count_derives_nars_ratio(self) -> None:
        assert effective_confidence(None, 1) == pytest.approx(0.5)
        assert effective_confidence(None, 2) == pytest.approx(2 / 3)
        assert effective_confidence(None, 4) == pytest.approx(0.8)
        assert effective_confidence(None, 9) == pytest.approx(0.9)

    def test_single_observation_is_the_neutral_point(self) -> None:
        """The k=1 identity: n=1 → 0.5 → c_mult exactly 1.0."""
        c = effective_confidence(None, 1)
        assert confidence_multiplier(c) == pytest.approx(1.0)

    def test_explicit_scalar_wins_over_count(self) -> None:
        assert effective_confidence(0.9, 2) == 0.9

    def test_counts_only_corroborate_never_distrust(self) -> None:
        """Derived confidence lives in [0.5, 1.0): monotonic, asymptotic."""
        derived = [effective_confidence(None, n) for n in range(1, 100)]
        assert all(c >= 0.5 for c in derived)
        assert all(c < 1.0 for c in derived)
        assert derived == sorted(derived)

    def test_k_constant_shape(self) -> None:
        n = 7
        assert effective_confidence(None, n) == pytest.approx(n / (n + EVIDENCE_K))


class TestResolveConfidence:
    """Tolerant reader for the raw provenance JSONB/node-attr dict."""

    def test_none_dict_is_neutral(self) -> None:
        assert resolve_confidence(None) is None

    def test_empty_dict_is_neutral(self) -> None:
        assert resolve_confidence({}) is None

    def test_provenance_without_confidence_claim_is_neutral(self) -> None:
        assert resolve_confidence({"source_type": "told", "verified": True}) is None

    def test_scalar_from_dict(self) -> None:
        assert resolve_confidence({"confidence": 0.7}) == 0.7

    def test_count_from_dict(self) -> None:
        assert resolve_confidence({"evidence_count": 4}) == pytest.approx(0.8)


class TestConfidenceMultiplier:
    def test_none_is_neutral(self) -> None:
        assert confidence_multiplier(None) == 1.0

    def test_half_is_neutral(self) -> None:
        assert confidence_multiplier(0.5) == pytest.approx(1.0)

    def test_bounded_swing(self) -> None:
        assert confidence_multiplier(1.0) == pytest.approx(1 + CONFIDENCE_ALPHA / 2)
        assert confidence_multiplier(0.0) == pytest.approx(1 - CONFIDENCE_ALPHA / 2)

    def test_high_confidence_boosts_low_dampens(self) -> None:
        assert confidence_multiplier(0.9) > 1.0
        assert confidence_multiplier(0.2) < 1.0


class TestConfidenceDecoupledFromStrength:
    """ADR-017 as amended (PR #73 review): strength is usage-only. Epistemic
    confidence is a retrieval-time modifier — caller-asserted trust must have
    no channel into the forgetting economy."""

    _now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def test_memory_strength_rejects_confidence_kwarg(self) -> None:
        with pytest.raises(TypeError):
            memory_strength(
                DEFAULT_SALIENCE, 0, self._now, now=self._now, confidence=0.9
            )


class TestCombineEvidence:
    """ADR-017 §4: dedup-by-source evidence combination for consolidation
    gists — distinct sources corroborate (sum), repetition does not (max)."""

    def test_empty_is_one(self) -> None:
        assert combine_evidence([]) == 1

    def test_provenance_less_parents_share_one_group(self) -> None:
        assert combine_evidence([None] * 5) == 1

    def test_distinct_sources_sum(self) -> None:
        provs = [{"source_id": "s1"}, {"source_id": "s2"}, {"source_id": "s3"}]
        assert combine_evidence(provs) == 3

    def test_repetition_from_one_source_maxes_not_sums(self) -> None:
        """The anti-poisoning guard: one source repeating a claim 50 times
        earns evidence 1, never 50."""
        assert combine_evidence([{"source_id": "attacker"}] * 50) == 1

    def test_max_within_a_source_group(self) -> None:
        provs = [
            {"source_id": "s1", "evidence_count": 3},
            {"source_id": "s1", "evidence_count": 5},
        ]
        assert combine_evidence(provs) == 5

    def test_mixed_attributed_and_unattributed(self) -> None:
        provs = [
            {"source_id": "s1", "evidence_count": 2},
            None,  # unattributed
            {"evidence_count": 4},  # no source_id → shares the None group
            {"source_id": "s2"},
        ]
        # s1: 2; s2: 1; unattributed: max(1, 4) = 4 → 7 (never 2+1+1+4=8)
        assert combine_evidence(provs) == 7

    def test_scalar_confidence_does_not_propagate(self) -> None:
        """An asserted 0.99 is not corroboration evidence (no principled
        scalar combination — the semiring follow-up)."""
        assert combine_evidence([{"source_id": "s1", "confidence": 0.99}]) == 1

    def test_prior_gists_cannot_snowball(self) -> None:
        """Derived gists carry no source_id → the unattributed group's max,
        so re-consolidating a lineage never accumulates evidence."""
        provs = [
            {"source_type": "derived", "evidence_count": 6},
            {"source_type": "derived", "evidence_count": 6},
        ]
        assert combine_evidence(provs) == 6
