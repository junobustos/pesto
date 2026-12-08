"""RetrievalTrace seam (LIT-069 / ADR-019): recording must never change ranking,
and every recorded intermediate must reconstruct the final score exactly.
"""

import datetime
from unittest.mock import AsyncMock

import pytest

from pesto_core.long_term.activation_retrieval import (
    GIST_VOTE_WEIGHT,
    RetrievalTrace,
    _rank_candidates,
    rank_candidates,
)
from pesto_core.long_term.salience import confidence_multiplier, memory_strength

_T0 = datetime.datetime(2026, 7, 1, 12, 0, tzinfo=datetime.timezone.utc)

_QUERY_RF = {"goals": ["ship safely"], "entities": ["deploy", "canary"]}
_WEIGHTS = {"goals": 0.6, "entities": 0.4}


def _make_store():
    """Mocked store; per repo convention activation results are keyed off the
    requested domain (side_effect), not a fixed list that masks ordering."""
    store = AsyncMock()

    async def activate_by_domain(tenant_id, domain, qvec, **kwargs):
        return {
            "goals": [(1, 0.9), (2, 0.5)],
            "entities": [(1, 0.6), (3, 0.8)],
        }.get(domain, [])

    store.activate_by_domain = AsyncMock(side_effect=activate_by_domain)
    store.activate_by_text = AsyncMock(return_value=[(2, 0.7), (3, 0.4)])
    store.get_action_metadata = AsyncMock(
        return_value={
            1: (0.7, 3, _T0, None, None, None),
            2: (0.5, 0, _T0, None, None, 0.8),
            3: (0.9, 1, _T0, _T0, None, None),
        }
    )

    async def get_linked_action_ids(tenant_id, action_ids, **kwargs):
        links = {1: [3], 2: [], 3: [1, 99]}  # 99: neighbor outside the pool
        return {aid: links.get(aid, []) for aid in action_ids}

    store.get_linked_action_ids = AsyncMock(side_effect=get_linked_action_ids)
    return store


def _make_embedder():
    embedder = AsyncMock()
    embedder.embed_batch = AsyncMock(
        side_effect=lambda texts: [[0.1, 0.2, 0.3] for _ in texts]
    )
    return embedder


async def _rank(trace=None):
    return await _rank_candidates(
        _make_store(),
        "t1",
        _QUERY_RF,
        _make_embedder(),
        top_k=3,
        agent_id="a1",
        domain_weights=dict(_WEIGHTS),
        half_life_hours=None,  # disable decay: no wall-clock in unit tests
        query_text="deploy canary safely",
        trace=trace,
    )


async def test_trace_recording_changes_nothing():
    baseline = await _rank()
    traced = await _rank(trace=RetrievalTrace())
    assert baseline == traced


async def test_trace_arithmetic_reconstructs_final_scores():
    trace = RetrievalTrace()
    ranked = await _rank(trace=trace)

    assert trace.domain_weights == _WEIGHTS
    assert trace.query_rf == _QUERY_RF
    assert trace.query_text == "deploy canary safely"
    assert trace.pool_sizes == {"goals": 2, "entities": 2, "text": 2}

    ranked_scores = dict(ranked)
    assert set(trace.w_sum) == {1, 2, 3}
    for aid in trace.w_sum:
        w_sum = sum(
            _WEIGHTS[d] * sim for d, sim in trace.domain_scores[aid].items()
        ) + GIST_VOTE_WEIGHT * trace.text_scores.get(aid, 0.0)
        assert trace.w_sum[aid] == pytest.approx(w_sum)
        assert trace.voted_score[aid] == pytest.approx(
            trace.w_sum[aid] * trace.breadth_bonus[aid]
        )
        # strength/confidence recomputed via the PRODUCTION helpers from the
        # recorded inputs — the trace must agree with its own provenance
        si = trace.strength_inputs[aid]
        assert trace.strength[aid] == pytest.approx(
            memory_strength(
                si["salience"],
                si["retrieval_count"],
                si["created_at"],
                si["last_retrieved_at"],
                replayed_at=si["replayed_at"],
                half_life_hours=None,
            )
        )
        assert trace.confidence_multiplier[aid] == pytest.approx(
            confidence_multiplier(si["confidence"])
        )
        assert trace.pre_link_score[aid] == pytest.approx(
            trace.voted_score[aid]
            * trace.strength[aid]
            * trace.confidence_multiplier[aid]
        )
        final = trace.pre_link_score[aid] + trace.link_bonus[aid]
        assert dict(trace.final)[aid] == pytest.approx(final)
        if aid in ranked_scores:
            assert ranked_scores[aid] == pytest.approx(final)

    # ranked output is exactly the head of the full traced ranking
    assert ranked == trace.final[: len(ranked)]


async def test_trace_records_breadth_and_gist_separation():
    trace = RetrievalTrace()
    await _rank(trace=trace)

    # action 1 activated by two domains -> bonus; 2 by one domain + gist -> none
    assert trace.breadth_bonus[1] > 1.0
    assert trace.breadth_bonus[2] == 1.0
    assert trace.text_scores[2] == 0.7
    assert 2 not in trace.domain_scores or "goals" in trace.domain_scores[2]
    # link neighbors recorded as used (out-of-pool neighbor kept in the list)
    assert trace.link_neighbors[1] == [3]
    assert trace.link_neighbors[3] == [1, 99]


async def test_public_rank_candidates_passes_trace_through():
    trace = RetrievalTrace()
    ranked = await rank_candidates(
        _make_store(),
        "t1",
        _QUERY_RF,
        _make_embedder(),
        top_k=2,
        agent_id="a1",
        domain_weights=dict(_WEIGHTS),
        half_life_hours=None,
        query_text="deploy canary safely",
        trace=trace,
    )
    assert trace.final and ranked == trace.final[:2]
