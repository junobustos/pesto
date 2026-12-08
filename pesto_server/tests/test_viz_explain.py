"""POST /viz/search-explain: rehearse wiring, what-if path, serialization."""

import datetime
import uuid
from unittest.mock import AsyncMock, patch

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_core.long_term.activation_retrieval import (
    ACTIVATION_POOL_SIZE,
    GIST_VOTE_WEIGHT,
    RetrievalTrace,
)
from pesto_server.app import create_app

_NS_ID = str(uuid.uuid4())
_HEADERS = {"X-API-Key": "lk_test"}
_T0 = datetime.datetime(2026, 7, 1, 12, 0, tzinfo=datetime.timezone.utc)


def _make_store(access: dict | None = None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=access)
    return store


def _fill_trace(trace: RetrievalTrace) -> None:
    trace.query_rf = {"goals": ["g"]}
    trace.domain_weights = {"goals": 1.0}
    trace.half_life_hours = 168.0
    trace.pool_sizes = {"goals": 2, "text": 1}
    trace.domain_scores = {7: {"goals": 0.9}, 8: {"goals": 0.4}}
    trace.text_scores = {7: 0.6}
    trace.w_sum = {7: 1.08, 8: 0.4}
    trace.breadth_bonus = {7: 1.0, 8: 1.0}
    trace.voted_score = {7: 1.08, 8: 0.4}
    trace.strength = {7: 1.1, 8: 0.9}
    trace.confidence_multiplier = {7: 1.0, 8: 1.05}
    trace.strength_inputs = {
        7: {
            "salience": 0.7,
            "retrieval_count": 3,
            "created_at": _T0,
            "last_retrieved_at": None,
            "replayed_at": None,
            "confidence": None,
        },
        8: {
            "salience": 0.5,
            "retrieval_count": 0,
            "created_at": _T0,
            "last_retrieved_at": _T0,
            "replayed_at": None,
            "confidence": 0.8,
        },
    }
    trace.pre_link_score = {7: 1.188, 8: 0.378}
    trace.link_neighbors = {7: [8], 8: [7]}
    trace.link_bonus = {7: 0.0378, 8: 0.1188}
    trace.final = [(7, 1.2258), (8, 0.4968)]


async def _post(store, payload, *, base=None, patch_rank=None):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        if base is not None:
            from pesto_server.app import get_app_state

            get_app_state().pool.get = lambda tid, aid="default": base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            if patch_rank is not None:
                with patch("pesto_server.routes.viz.rank_candidates", patch_rank):
                    return await client.post(
                        "/viz/search-explain", headers=_HEADERS, json=payload
                    )
            return await client.post(
                "/viz/search-explain", headers=_HEADERS, json=payload
            )


async def test_rehearse_true_uses_production_facade_with_trace():
    store = _make_store()
    base = AsyncMock()

    async def retrieve_with_ids(query, *, top_k, namespace_id, session_id, trace):
        _fill_trace(trace)
        return [
            {"id": 7, "text": "m7", "source_agent_id": "a1"},
            {"id": 8, "text": "m8", "source_agent_id": "a2"},
        ]

    base.retrieve_with_ids = AsyncMock(side_effect=retrieve_with_ids)

    resp = await _post(
        store, {"query": "why", "top_k": 2, "session_id": "s1"}, base=base
    )

    assert resp.status_code == 200
    body = resp.json()
    kwargs = base.retrieve_with_ids.await_args.kwargs
    assert isinstance(kwargs["trace"], RetrievalTrace)
    assert kwargs["session_id"] == "s1"

    assert [r["rank"] for r in body["results"]] == [1, 2]
    assert body["results"][0] == {
        "id": 7,
        "text": "m7",
        "source_agent_id": "a1",
        "rank": 1,
        "final_score": 1.2258,
    }
    tr = body["trace"]
    assert tr["rehearsed"] is True
    assert tr["constants"]["gist_vote_weight"] == GIST_VOTE_WEIGHT
    assert tr["constants"]["pool_size"] == ACTIVATION_POOL_SIZE
    c7 = tr["candidates"][0]
    assert c7["id"] == 7 and c7["rank"] == 1
    assert c7["gist_score"] == 0.6
    assert c7["strength_inputs"]["created_at"] == _T0.isoformat()
    assert c7["strength_inputs"]["last_retrieved_at"] is None
    assert c7["link_neighbors"] == [8]
    assert tr["candidates"][1]["confidence_multiplier"] == 1.05


async def test_rehearse_false_uses_side_effect_free_primitive():
    store = _make_store()
    store.get_action_subgraphs = AsyncMock(
        return_value=[{"id": 7, "action_text": "t7", "agent_id": "a1"}]
    )
    base = AsyncMock()  # must NOT be used for retrieval on this path

    async def fake_rank(store_, tenant_id, q_rf, embedder, *, top_k, trace, **kw):
        _fill_trace(trace)
        return [(7, 1.2258)]

    rank = AsyncMock(side_effect=fake_rank)
    resp = await _post(
        store,
        {
            "query": "why",
            "rehearse": False,
            "query_rf": {"goals": ["g"]},
            "top_k": 1,
        },
        base=base,
        patch_rank=rank,
    )

    assert resp.status_code == 200
    body = resp.json()
    base.retrieve_with_ids.assert_not_awaited()
    base._generate_rf.assert_not_awaited()  # query_rf supplied -> no LLM
    assert rank.await_args.args[2] == {"goals": ["g"]}
    assert body["results"] == [
        {
            "id": 7,
            "text": "t7",
            "source_agent_id": "a1",
            "rank": 1,
            "final_score": 1.2258,
        }
    ]
    assert body["trace"]["rehearsed"] is False


async def test_explain_namespace_acl_enforced():
    store = _make_store(
        access={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": True,
            "can_read": False,
            "can_write": False,
        }
    )
    resp = await _post(store, {"query": "q", "namespace_id": _NS_ID}, base=AsyncMock())
    assert resp.status_code == 403


async def test_max_candidates_trims_serialized_trace():
    store = _make_store()
    base = AsyncMock()

    async def retrieve_with_ids(query, *, top_k, namespace_id, session_id, trace):
        _fill_trace(trace)
        return [{"id": 7, "text": "m7", "source_agent_id": "a1"}]

    base.retrieve_with_ids = AsyncMock(side_effect=retrieve_with_ids)
    resp = await _post(
        store, {"query": "why", "top_k": 1, "max_candidates": 1}, base=base
    )
    assert len(resp.json()["trace"]["candidates"]) == 1
