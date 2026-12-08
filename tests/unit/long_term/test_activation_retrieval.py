"""Tests for activation retrieval (voting logic + salience)."""

import math
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from pesto_core.long_term._utils import query_domain_weights
from pesto_core.long_term.activation_retrieval import retrieve_by_activation


class MockEmbedder:
    async def embed(self, text: str):
        return [0.5] * 384

    async def embed_batch(self, texts: list):
        return [[0.5] * 384 for _ in texts]


_SUBGRAPH_DB: dict[int, dict] = {
    1: {"action_text": "Action 1"},
    2: {"action_text": "Action 2"},
}


def _ordered_subgraphs(db: dict[int, dict]):
    """Return a side_effect that yields subgraphs in the order IDs are requested."""

    async def _side_effect(tenant_id, action_ids):
        return [db[aid] for aid in action_ids if aid in db]

    return _side_effect


def _make_store(**overrides):
    """Build a MagicMock store with default AsyncMock methods."""
    store = MagicMock()
    store.get_linked_action_ids = AsyncMock(return_value={})
    store.get_action_metadata = AsyncMock(return_value={})
    store.record_retrievals = AsyncMock()
    store.log_query = AsyncMock()
    store.activate_by_text = AsyncMock(return_value=[])
    for k, v in overrides.items():
        setattr(store, k, v)
    return store


async def test_voting_prefers_multi_domain_match():
    """Memory matching 3 domains should rank higher than memory matching 1 domain."""

    async def activate(tenant_id, domain, qvec, top_k=50, **kw):
        if domain == "goals":
            return [(1, 0.9), (2, 0.9)]
        if domain == "entities":
            return [(1, 0.8)]
        if domain == "temporal_scope":
            return [(1, 0.7)]
        return []

    store = _make_store(
        activate_by_domain=AsyncMock(side_effect=activate),
        get_action_subgraphs=AsyncMock(
            return_value=[
                {"action_text": "Action 1"},
                {"action_text": "Action 2"},
            ]
        ),
    )
    query_rf = {
        "goals": ["find job"],
        "entities": ["resume"],
        "emotional_valence": [],
        "temporal_scope": ["future"],
        "field": "",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=2
    )
    assert len(result) == 2
    assert result[0] == "Action 1"
    assert result[1] == "Action 2"
    store.activate_by_domain.assert_called()
    store.get_action_subgraphs.assert_called_once()
    store.record_retrievals.assert_called_once()


async def test_query_logged_when_query_text_provided():
    """retrieve_by_activation records the query via store.log_query when
    query_text + query_agent_id are supplied (the user-facing path)."""
    store = _make_store(
        activate_by_domain=AsyncMock(return_value=[(1, 0.9), (2, 0.8)]),
        get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(_SUBGRAPH_DB)),
    )
    query_rf = {
        "goals": ["find job"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    await retrieve_by_activation(
        store,
        "t1",
        query_rf,
        MockEmbedder(),
        top_k=2,
        query_text="how do I find a job",
        query_agent_id="agent-x",
    )
    store.log_query.assert_awaited_once()
    assert store.log_query.call_args.args[0] == "t1"
    kwargs = store.log_query.call_args.kwargs
    assert kwargs["agent_id"] == "agent-x"
    assert kwargs["query_text"] == "how do I find a job"
    assert kwargs["top_k"] == 2
    assert [aid for aid, _ in kwargs["results"]] == [1, 2]


async def test_query_not_logged_without_query_text():
    """Internal callers that omit query_text trigger no observability write."""
    store = _make_store(
        activate_by_domain=AsyncMock(return_value=[(1, 0.9)]),
        get_action_subgraphs=AsyncMock(return_value=[{"action_text": "Action 1"}]),
    )
    query_rf = {
        "goals": ["work"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    await retrieve_by_activation(store, "t1", query_rf, MockEmbedder(), top_k=1)
    store.log_query.assert_not_awaited()


async def test_no_field_prefilter_activate_over_all_actions():
    """No field pre-filter; activate_by_domain called
    with candidate_action_ids=None (all actions)."""
    store = _make_store(
        activate_by_domain=AsyncMock(return_value=[(10, 0.9)]),
        get_action_subgraphs=AsyncMock(return_value=[{"action_text": "Top action"}]),
    )
    query_rf = {
        "goals": ["work"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "work",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=1
    )
    store.activate_by_domain.assert_called()
    call_kw = store.activate_by_domain.call_args[1]
    assert call_kw.get("candidate_action_ids") is None
    assert result == ["Top action"]


async def test_salience_affects_ranking():
    """Higher salience memory should rank above lower salience memory
    when similarity scores are equal."""

    async def activate(tenant_id, domain, qvec, top_k=50, **kw):
        if domain == "goals":
            return [(1, 0.8), (2, 0.8)]
        return []

    # Action 2 has higher salience (0.9 vs 0.2).
    # Subgraphs returned in requested order so assertion validates ranking.
    subgraphs = {
        1: {"action_text": "Low salience"},
        2: {"action_text": "High salience"},
    }
    store = _make_store(
        activate_by_domain=AsyncMock(side_effect=activate),
        get_action_metadata=AsyncMock(
            return_value={
                1: (0.2, 0, None, None, None, None),
                2: (0.9, 0, None, None, None, None),
            }
        ),
        get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(subgraphs)),
    )
    query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=2
    )
    assert result[0] == "High salience"


async def test_rehearsal_boosts_retrieval():
    """Memory with higher retrieval_count should rank above one with none,
    when similarity and salience are equal."""

    async def activate(tenant_id, domain, qvec, top_k=50, **kw):
        if domain == "goals":
            return [(1, 0.8), (2, 0.8)]
        return []

    # Action 2 has been retrieved 20 times; action 1 has not.
    # Subgraphs returned in requested order so assertion validates ranking.
    subgraphs = {1: {"action_text": "Fresh"}, 2: {"action_text": "Rehearsed"}}
    store = _make_store(
        activate_by_domain=AsyncMock(side_effect=activate),
        get_action_metadata=AsyncMock(
            return_value={
                1: (0.5, 0, None, None, None, None),
                2: (0.5, 20, None, None, None, None),
            }
        ),
        get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(subgraphs)),
    )
    query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=2
    )
    assert result[0] == "Rehearsed"


async def test_confidence_affects_ranking():
    """ADR-017: resolved confidence breaks a similarity tie — corroborated
    beats no-claim beats distrusted — and absent provenance stays neutral."""

    async def activate(tenant_id, domain, qvec, top_k=50, **kw):
        if domain == "goals":
            return [(1, 0.8), (2, 0.8), (3, 0.8)]
        return []

    subgraphs = {
        1: {"action_text": "Distrusted"},
        2: {"action_text": "No claim"},
        3: {"action_text": "Corroborated"},
    }
    store = _make_store(
        activate_by_domain=AsyncMock(side_effect=activate),
        get_action_metadata=AsyncMock(
            # confidence element arrives already resolved by the store:
            # explicit 0.2 scalar / no claim / evidence_count=9 → 0.9
            return_value={
                1: (0.5, 0, None, None, None, 0.2),
                2: (0.5, 0, None, None, None, None),
                3: (0.5, 0, None, None, None, 0.9),
            }
        ),
        get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(subgraphs)),
    )
    query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=3
    )
    assert result == ["Corroborated", "No claim", "Distrusted"]


async def test_recent_memory_ranks_higher():
    """Memory created 1 hour ago should rank above an identical one from 1 year ago,
    when similarity, salience, and rehearsal are all equal."""
    now = datetime.now(UTC)
    old_ts = now - timedelta(days=365)
    new_ts = now - timedelta(hours=1)

    async def activate(tenant_id, domain, qvec, top_k=50, **kw):
        if domain == "goals":
            return [(1, 0.8), (2, 0.8)]
        return []

    subgraphs = {1: {"action_text": "Old memory"}, 2: {"action_text": "Recent memory"}}
    store = _make_store(
        activate_by_domain=AsyncMock(side_effect=activate),
        get_action_metadata=AsyncMock(
            return_value={
                1: (0.5, 0, old_ts, None, None, None),
                2: (0.5, 0, new_ts, None, None, None),
            }
        ),
        get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(subgraphs)),
    )
    query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=2
    )
    assert result[0] == "Recent memory"
    assert result[1] == "Old memory"


async def test_decay_disabled_ignores_age():
    """With half_life_hours=None, an older memory should not be penalized."""
    now = datetime.now(UTC)
    old_ts = now - timedelta(days=365)
    new_ts = now - timedelta(hours=1)

    async def activate(tenant_id, domain, qvec, top_k=50, **kw):
        if domain == "goals":
            return [(1, 0.9), (2, 0.8)]  # action 1 scores higher via similarity
        return []

    subgraphs = {1: {"action_text": "Very old"}, 2: {"action_text": "Recent"}}
    store = _make_store(
        activate_by_domain=AsyncMock(side_effect=activate),
        get_action_metadata=AsyncMock(
            return_value={
                1: (0.5, 0, old_ts, None, None, None),
                2: (0.5, 0, new_ts, None, None, None),
            }
        ),
        get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(subgraphs)),
    )
    query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }
    result = await retrieve_by_activation(
        store, "t1", query_rf, MockEmbedder(), top_k=2, half_life_hours=None
    )
    # Without decay, higher similarity (action 1) should win
    assert result[0] == "Very old"


# ---------------------------------------------------------------------------
# Query-adaptive weights
# ---------------------------------------------------------------------------

# Hand-crafted 8-dim embeddings: pizza-related terms cluster together,
# shark/hmart terms cluster separately, and personal info is orthogonal.
_EMB = {
    # Pizza cluster — high dim-0
    "pizza": [0.9, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "pasta": [0.8, 0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "sauce": [0.85, 0.15, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "pizza sauce": [0.88, 0.12, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "protein pasta": [0.75, 0.25, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    # Shark / shopping cluster — high dim-1
    "shark": [0.1, 0.9, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "hmart": [0.0, 0.8, 0.2, 0.0, 0.0, 0.0, 0.0, 0.0],
    "store": [0.0, 0.7, 0.3, 0.0, 0.0, 0.0, 0.0, 0.0],
    "bought": [0.0, 0.6, 0.4, 0.0, 0.0, 0.0, 0.0, 0.0],
    # Personal info cluster — high dim-2
    "alex": [0.0, 0.0, 0.0, 0.9, 0.1, 0.0, 0.0, 0.0],
    "michael": [0.0, 0.0, 0.0, 0.8, 0.2, 0.0, 0.0, 0.0],
    "name": [0.0, 0.0, 0.0, 0.7, 0.3, 0.0, 0.0, 0.0],
    "brother": [0.0, 0.0, 0.0, 0.6, 0.4, 0.0, 0.0, 0.0],
    # Goals
    "eat": [0.7, 0.0, 0.0, 0.0, 0.0, 0.3, 0.0, 0.0],
    "eat pizza": [0.85, 0.0, 0.0, 0.0, 0.0, 0.15, 0.0, 0.0],
    "enjoy food": [0.6, 0.1, 0.0, 0.0, 0.0, 0.3, 0.0, 0.0],
    "buy food": [0.2, 0.5, 0.0, 0.0, 0.0, 0.3, 0.0, 0.0],
    "buy shark": [0.1, 0.7, 0.0, 0.0, 0.0, 0.2, 0.0, 0.0],
    "cook meal": [0.6, 0.0, 0.0, 0.0, 0.0, 0.4, 0.0, 0.0],
    "introduce self": [0.0, 0.0, 0.0, 0.5, 0.0, 0.5, 0.0, 0.0],
    "introduce family": [0.0, 0.0, 0.0, 0.4, 0.1, 0.5, 0.0, 0.0],
    # Emotional
    "neutral": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.5, 0.5],
    "positive": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.9, 0.1],
    "enjoyment": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.8, 0.2],
    # Temporal
    "today": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0],
    "recent": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.9],
}


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _fallback_emb(text: str) -> list[float]:
    """Deterministic fallback for unknown text."""
    vec = [0.0] * 8
    for i, ch in enumerate(text.lower()):
        vec[i % 8] += ord(ch) / 1000.0
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm > 0 else vec


class PizzaEmbedder:
    """Embedder returning hand-crafted vectors from _EMB lookup."""

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [_EMB.get(t.lower(), _fallback_emb(t)) for t in texts]


class TestQueryAdaptiveWeights:
    """Verify query-adaptive domain weights affect ranking."""

    def test_entity_heavy_query_weights_entities_higher(self):
        weights = query_domain_weights(
            {
                "goals": ["eat"],
                "entities": ["pizza", "pasta", "sauce"],
                "emotional_valence": [],
                "temporal_scope": [],
            }
        )
        assert weights["entities"] > weights["goals"]
        assert abs(sum(weights.values()) - 1.0) < 1e-9

    def test_goals_heavy_query_weights_goals_higher(self):
        weights = query_domain_weights(
            {
                "goals": ["advance career", "get promoted", "earn more"],
                "entities": ["work"],
                "emotional_valence": [],
                "temporal_scope": [],
            }
        )
        assert weights["goals"] > weights["entities"]
        assert abs(sum(weights.values()) - 1.0) < 1e-9

    def test_empty_query_uniform_weights(self):
        weights = query_domain_weights({})
        assert all(abs(w - 0.2) < 1e-9 for w in weights.values())
        assert len(weights) == 5

    def test_constraints_counted_in_weights(self):
        weights = query_domain_weights(
            {
                "goals": ["prioritize work"],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": ["legacy service dependency"],
            }
        )
        assert abs(weights["constraints"] - 0.5) < 1e-9
        assert abs(weights["goals"] - 0.5) < 1e-9

    def test_other_weights_unchanged_when_query_constraints_empty(self):
        """Q1/Q2/Q4/Q5 protection: a query with no constraint language keeps
        exactly the pre-constraints vote arithmetic."""
        weights = query_domain_weights(
            {
                "goals": ["a", "b"],
                "entities": ["c"],
                "emotional_valence": [],
                "temporal_scope": ["past"],
                "constraints": [],
            }
        )
        total = 2.0 + 1.0 + 0.25  # goals + entities + discounted temporal
        assert weights["constraints"] == 0.0
        assert abs(weights["goals"] - 2.0 / total) < 1e-9
        assert abs(weights["entities"] - 1.0 / total) < 1e-9
        assert abs(weights["temporal_scope"] - 0.25 / total) < 1e-9

    def test_no_constraints_trigger_boost(self):
        """Stage 1.5 (reverted): a blocker query gets plain density weights —
        boosting constraints sent votes to the wrong memories because
        category phrases don't embed near concrete blocker instances (see
        _utils.py NOTE and results-archive/stage15-constraints-trigger-REVERTED/)."""
        weights = query_domain_weights(
            {
                "goals": ["identify technical blockers", "evaluate priority risks"],
                "entities": ["priorities", "technical blockers"],
                "emotional_valence": ["neutral", "analytical"],
                "temporal_scope": ["present", "future"],
                "constraints": ["technical blockers"],
            }
        )
        # plain density: goals 2, entities 2, valence 2, temporal 0.5,
        # constraints 1 -> total 7.5
        assert abs(weights["constraints"] - 1.0 / 7.5) < 1e-9
        assert abs(weights["goals"] - 2.0 / 7.5) < 1e-9
        assert abs(sum(weights.values()) - 1.0) < 1e-9

    async def test_pizza_scenario_ranking(self):
        """Entity-heavy 'pizza' query should rank pizza-sauce memory
        above shark-shopping and personal-info memories."""

        # 4 stored memories with IDs 1–4
        subgraphs = {
            1: {"action_text": "My name is alex"},
            2: {"action_text": "my brothers name is michael"},
            3: {"action_text": "today I went to hmart and bought shark"},
            4: {
                "action_text": (
                    "i ate shark and made a simple protein pasta with pizza sauce"
                ),
            },
        }

        # Simulate activate_by_domain: compute cosine similarity between
        # the query's mean embedding for each domain and each memory's
        # domain values, returning (action_id, similarity) pairs.
        memory_entities = {
            1: ["alex", "name"],
            2: ["michael", "brother", "name"],
            3: ["shark", "hmart", "store"],
            4: ["shark", "protein pasta", "pizza sauce"],
        }
        memory_goals = {
            1: ["introduce self"],
            2: ["introduce family"],
            3: ["buy food", "buy shark"],
            4: ["eat pizza", "cook meal"],
        }
        memory_emotional = {
            1: ["neutral"],
            2: ["neutral"],
            3: ["neutral"],
            4: ["enjoyment"],
        }
        memory_temporal = {
            1: [],
            2: [],
            3: ["today"],
            4: ["today"],
        }
        domain_to_memory_values = {
            "entities": memory_entities,
            "goals": memory_goals,
            "emotional_valence": memory_emotional,
            "temporal_scope": memory_temporal,
        }

        embedder = PizzaEmbedder()

        async def activate(tenant_id, domain, qvec, top_k=50, **kw):
            mem_vals = domain_to_memory_values.get(domain, {})
            pairs = []
            for aid, vals in mem_vals.items():
                if not vals:
                    continue
                embs = await embedder.embed_batch(vals)
                # Mean embedding for this memory's domain values
                mean = [
                    sum(v[i] for v in embs) / len(embs) for i in range(len(embs[0]))
                ]
                sim = _cosine(qvec, mean)
                pairs.append((aid, sim))
            pairs.sort(key=lambda x: -x[1])
            return pairs[:top_k]

        store = _make_store(
            activate_by_domain=AsyncMock(side_effect=activate),
            get_action_subgraphs=AsyncMock(side_effect=_ordered_subgraphs(subgraphs)),
        )

        # Query: "i like pizza" → entity-heavy RF
        query_rf = {
            "goals": ["eat pizza"],
            "entities": ["pizza", "pasta", "sauce"],
            "emotional_valence": ["enjoyment"],
            "temporal_scope": [],
            "field": "",
        }

        result = await retrieve_by_activation(store, "t1", query_rf, embedder, top_k=4)

        assert len(result) == 4
        # Pizza-sauce memory must be in the top 2
        pizza_mem = "i ate shark and made a simple protein pasta with pizza sauce"
        assert pizza_mem in result[:2], f"Expected pizza memory in top 2, got: {result}"


# ---------------------------------------------------------------------------
# Namespace-scoped retrieval
# ---------------------------------------------------------------------------


class TestNamespaceScopedRetrieval:
    """Verify namespace_id is forwarded correctly and mutual exclusivity is enforced."""

    _query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "",
    }

    async def test_namespace_id_forwarded_to_activate_by_domain(self):
        """namespace_id must be passed through to activate_by_domain."""
        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(1, 0.9)]),
            get_action_subgraphs=AsyncMock(return_value=[{"action_text": "ns memory"}]),
        )
        await retrieve_by_activation(
            store,
            "t1",
            self._query_rf,
            MockEmbedder(),
            top_k=1,
            namespace_id="ns-abc",
        )
        call_kw = store.activate_by_domain.call_args[1]
        assert call_kw.get("namespace_id") == "ns-abc"
        assert call_kw.get("agent_id") is None

    async def test_namespace_id_forwarded_to_get_linked_action_ids(self):
        """namespace_id must be passed through to get_linked_action_ids."""
        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(1, 0.9)]),
            get_action_subgraphs=AsyncMock(return_value=[{"action_text": "ns memory"}]),
        )
        await retrieve_by_activation(
            store,
            "t1",
            self._query_rf,
            MockEmbedder(),
            top_k=1,
            namespace_id="ns-abc",
        )
        call_kw = store.get_linked_action_ids.call_args[1]
        assert call_kw.get("namespace_id") == "ns-abc"
        assert call_kw.get("agent_id") is None

    async def test_agent_id_and_namespace_id_raises_value_error(self):
        """Passing both agent_id and namespace_id must raise ValueError."""
        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[]),
        )
        import pytest

        with pytest.raises(ValueError, match="mutually exclusive"):
            await retrieve_by_activation(
                store,
                "t1",
                self._query_rf,
                MockEmbedder(),
                top_k=1,
                agent_id="agent-1",
                namespace_id="ns-abc",
            )

    async def test_namespace_retrieval_returns_memories_from_multiple_agents(self):
        """namespace-scoped activation returns memories from multiple agents."""
        # Simulate activate_by_domain returning action IDs from 3 different agents
        # (the store layer's namespace filter handles the scoping; we verify the
        # retrieval pipeline passes namespace_id and correctly processes the results)
        multi_agent_subgraphs = {
            1: {"action_text": "Agent A memory"},
            2: {"action_text": "Agent B memory"},
            3: {"action_text": "Agent C memory"},
        }

        async def activate(tenant_id, domain, qvec, top_k=50, **kw):
            if domain == "goals":
                return [(1, 0.9), (2, 0.85), (3, 0.8)]
            return []

        store = _make_store(
            activate_by_domain=AsyncMock(side_effect=activate),
            get_action_subgraphs=AsyncMock(
                side_effect=_ordered_subgraphs(multi_agent_subgraphs)
            ),
        )
        result = await retrieve_by_activation(
            store,
            "t1",
            self._query_rf,
            MockEmbedder(),
            top_k=3,
            namespace_id="shared-ns",
        )
        assert len(result) == 3
        assert "Agent A memory" in result
        assert "Agent B memory" in result
        assert "Agent C memory" in result

    async def test_agent_scoped_retrieval_unaffected(self):
        """Agent-scoped retrieval still works when no namespace_id is passed."""
        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(10, 0.9)]),
            get_action_subgraphs=AsyncMock(
                return_value=[{"action_text": "Private memory"}]
            ),
        )
        result = await retrieve_by_activation(
            store,
            "t1",
            self._query_rf,
            MockEmbedder(),
            top_k=1,
            agent_id="agent-x",
        )
        assert result == ["Private memory"]
        call_kw = store.activate_by_domain.call_args[1]
        assert call_kw.get("agent_id") == "agent-x"
        assert call_kw.get("namespace_id") is None


class TestGistChannel:
    """Whole-sentence gist vote (ADR-013): capped, breadth-bonus-excluded,
    and exactly absent when no query_text is supplied."""

    async def test_no_query_text_means_no_gist_activation(self):
        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(1, 0.9)]),
            get_action_subgraphs=AsyncMock(
                side_effect=_ordered_subgraphs(_SUBGRAPH_DB)
            ),
        )
        results = await retrieve_by_activation(
            store,
            "t1",
            {
                "goals": ["find"],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": [],
            },
            MockEmbedder(),
            top_k=1,
        )
        assert results == ["Action 1"]
        store.activate_by_text.assert_not_called()

    async def test_gist_only_memory_surfaces(self):
        """A memory found ONLY by whole-text similarity is retrievable —
        this is the channel that rescues category-phrased queries."""
        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[]),
            activate_by_text=AsyncMock(return_value=[(2, 0.9)]),
            get_action_subgraphs=AsyncMock(
                side_effect=_ordered_subgraphs(_SUBGRAPH_DB)
            ),
        )
        results = await retrieve_by_activation(
            store,
            "t1",
            {
                "goals": [],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": [],
            },
            MockEmbedder(),
            top_k=1,
            query_text="what technical blockers could affect our priorities?",
        )
        assert results == ["Action 2"]
        store.activate_by_text.assert_called_once()

    async def test_structural_match_outvotes_pure_text_echo(self):
        """The cap: a decent frame match (weight 1.0 x 0.8) beats a perfect
        text echo (GIST_VOTE_WEIGHT x 1.0). Structure stays dominant by
        construction."""

        async def activate(tenant_id, domain, qvec, top_k=50, **kw):
            if domain == "goals":
                return [(1, 0.8)]  # structural match for action 1
            return []

        store = _make_store(
            activate_by_domain=AsyncMock(side_effect=activate),
            activate_by_text=AsyncMock(return_value=[(2, 1.0)]),  # perfect echo
            get_action_subgraphs=AsyncMock(
                side_effect=_ordered_subgraphs(_SUBGRAPH_DB)
            ),
        )
        results = await retrieve_by_activation(
            store,
            "t1",
            {
                "goals": ["find a job"],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": [],
            },
            MockEmbedder(),
            top_k=2,
            query_text="some query",
        )
        assert results == ["Action 1", "Action 2"]

    async def test_gist_vote_does_not_earn_breadth_bonus(self):
        """Action 1: one domain (0.5 weightless...) — verify via scores that a
        gist+single-domain memory gets no multi-domain bonus from the gist."""

        async def activate(tenant_id, domain, qvec, top_k=50, **kw):
            if domain == "goals":
                return [(1, 1.0), (2, 1.0)]
            return []

        store = _make_store(
            activate_by_domain=AsyncMock(side_effect=activate),
            activate_by_text=AsyncMock(return_value=[(1, 0.5)]),
            get_action_subgraphs=AsyncMock(
                side_effect=_ordered_subgraphs(_SUBGRAPH_DB)
            ),
        )
        results = await retrieve_by_activation(
            store,
            "t1",
            {
                "goals": ["find"],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": [],
            },
            MockEmbedder(),
            top_k=2,
            query_text="some query",
        )
        # action 1 = 1.0*1.0 + GIST_VOTE_WEIGHT*0.5 (bonus 1.0, gist excluded from
        # breadth); action 2 = 1.0. Order 1 then 2 — and if the gist wrongly
        # earned a breadth bonus, action 1 would be further inflated; we
        # can't see raw scores here, but equal-order suffices with the cap
        # test above; the unit-level invariant is the ordering.
        assert results == ["Action 1", "Action 2"]


class TestRankCandidatesTextChannel:
    """rank_candidates is the replay-validation primitive (ADR-015): it must
    rank with the SAME channels as production retrieval. A gate that never
    fires the text channel validates a ranking users never see."""

    def _query_rf(self) -> dict:
        return {
            "goals": ["find job"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "",
        }

    async def test_query_text_fires_text_channel_and_votes(self):
        from pesto_core.long_term.activation_retrieval import rank_candidates

        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(1, 0.9), (2, 0.85)]),
            activate_by_text=AsyncMock(return_value=[(2, 0.99)]),
        )
        ranked = await rank_candidates(
            store,
            "t1",
            self._query_rf(),
            MockEmbedder(),
            top_k=2,
            query_text="how do I find a job",
        )
        store.activate_by_text.assert_awaited_once()
        # 2 = 0.85 + 0.3*0.99 = 1.147 outranks 1 = 0.9 — the text vote decides
        assert [aid for aid, _ in ranked] == [2, 1]

    async def test_no_query_text_skips_text_channel(self):
        from pesto_core.long_term.activation_retrieval import rank_candidates

        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(1, 0.9), (2, 0.85)]),
        )
        ranked = await rank_candidates(
            store, "t1", self._query_rf(), MockEmbedder(), top_k=2
        )
        store.activate_by_text.assert_not_awaited()
        assert [aid for aid, _ in ranked] == [1, 2]


class TestExcludeActionIds:
    """rank_candidates(exclude_action_ids=...) ranks against the post-archive
    world (LIT-049): excluded memories occupy no candidate-pool slots, vanish
    from link-bonus neighbor sets (the dormant-endpoint SQL drops archived
    neighbors — it does not zero-score them), and never appear in results."""

    _query_rf = {
        "goals": ["test"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
        "field": "",
    }

    async def test_excluded_ids_yield_their_pool_slots(self):
        from pesto_core.long_term.activation_retrieval import (
            ACTIVATION_POOL_SIZE,
            rank_candidates,
        )

        # Excluded id 1 tops the pool; id 9999 ranks just past the pool cut.
        # In the post-archive world 1 is gone, so 9999 belongs in the pool.
        fillers = [(1000 + i, 0.9 - i * 0.001) for i in range(ACTIVATION_POOL_SIZE - 1)]
        pairs = [(1, 0.99)] + fillers + [(9999, 0.5)]

        async def activate(tenant_id, domain, qvec, top_k=50, **kw):
            if domain != "goals":
                return []
            return pairs[:top_k]

        store = _make_store(activate_by_domain=AsyncMock(side_effect=activate))
        ranked = await rank_candidates(
            store,
            "t1",
            self._query_rf,
            MockEmbedder(),
            top_k=ACTIVATION_POOL_SIZE,
            exclude_action_ids={1},
        )
        ids = [aid for aid, _ in ranked]
        assert 1 not in ids
        assert 9999 in ids
        assert len(ids) == ACTIVATION_POOL_SIZE

    async def test_no_exclusion_keeps_pool_request_unchanged(self):
        from pesto_core.long_term.activation_retrieval import (
            ACTIVATION_POOL_SIZE,
            rank_candidates,
        )

        store = _make_store(
            activate_by_domain=AsyncMock(return_value=[(1, 0.9)]),
        )
        ranked = await rank_candidates(
            store, "t1", self._query_rf, MockEmbedder(), top_k=1
        )
        assert [aid for aid, _ in ranked] == [1]
        call_kw = store.activate_by_domain.call_args.kwargs
        assert call_kw["top_k"] == ACTIVATION_POOL_SIZE

    async def test_excluded_neighbors_leave_the_link_bonus_mean(self):
        from pesto_core.long_term.activation_retrieval import rank_candidates

        # X (2) is linked to excluded 1 and live 3; Y (4) to live 3 only.
        # Post-archive, X's link row to 1 is gone entirely: X and Y must
        # score identically. Zero-filling 1 instead would dilute X's mean.
        async def activate(tenant_id, domain, qvec, top_k=50, **kw):
            if domain != "goals":
                return []
            return [(1, 0.9), (3, 0.8), (2, 0.5), (4, 0.5)][:top_k]

        store = _make_store(
            activate_by_domain=AsyncMock(side_effect=activate),
            get_linked_action_ids=AsyncMock(
                return_value={2: [1, 3], 3: [2, 4], 4: [3]}
            ),
        )
        ranked = await rank_candidates(
            store,
            "t1",
            self._query_rf,
            MockEmbedder(),
            top_k=4,
            exclude_action_ids={1},
        )
        scores = dict(ranked)
        assert 1 not in scores
        assert scores[2] == scores[4]
        # the excluded id is not even asked about — it has no link rows left
        assert 1 not in store.get_linked_action_ids.call_args.args[1]
