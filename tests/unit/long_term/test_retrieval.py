"""Unit tests for LTM retrieval (query-as-memory, cosine similarity over embeddings)."""

from datetime import UTC, datetime, timedelta

import networkx as nx
from loguru import logger

from pesto_core.long_term import (
    LongTermMemory,
    extract_reference_frame_for_action,
    reference_frame_similarity,
    retrieve_actions,
)
from pesto_core.long_term.memory import EMBEDDING_ATTR, NODE_TYPE_ATTR, NODE_TYPES
from pesto_core.long_term.retrieval import _query_field_weights


def _make_sectioned_graph(
    action: str,
    goals: list[str],
    entities: list[str],
    emotional_valence: list[str],
    temporal_scope: list[str],
    field: str,
) -> nx.Graph:
    """Build a small encoder-style graph for one memory."""
    g = nx.Graph()
    g.add_node(action, **{NODE_TYPE_ATTR: NODE_TYPES["action"]})

    for section_name, nodes in [
        ("goals", goals),
        ("entities", entities),
        ("emotional_valence", emotional_valence),
        ("temporal_scope", temporal_scope),
        ("field", [field] if field else []),
    ]:
        if not nodes:
            continue
        g.add_node(section_name, **{NODE_TYPE_ATTR: NODE_TYPES["section"]})
        for node in nodes:
            g.add_node(node, **{NODE_TYPE_ATTR: NODE_TYPES["value"]})
            g.add_edge(action, node)
            g.add_edge(section_name, node)
        for i, a in enumerate(nodes):
            for b in nodes[i + 1 :]:
                g.add_edge(a, b)

    return g


def _merge_graphs(*graphs: nx.Graph) -> nx.Graph:
    """Merge multiple graphs into one (like LTM.add)."""
    out = nx.Graph()
    for g in graphs:
        out.add_nodes_from(g.nodes(data=True))
        out.add_edges_from(g.edges())
    return out


class MockEmbedder:
    """Mock embedder returning a fixed vector so cosine similarity is predictable."""

    def __init__(self, vec: list[float] | None = None):
        self.vec = vec or [0.5, 0.5, 0.5]

    async def embed(self, text: str):
        return self.vec

    async def embed_batch(self, texts: list):
        return [self.vec] * len(texts)


def _attach_embeddings(graph: nx.Graph, vec: list[float]) -> None:
    """Set EMBEDDING_ATTR on all value nodes (tests that build graphs by hand)."""
    for n in graph:
        if graph.nodes[n].get(NODE_TYPE_ATTR) == NODE_TYPES["value"]:
            graph.nodes[n][EMBEDDING_ATTR] = vec


class TestExtractReferenceFrameForAction:
    """Test extraction of reference frame from graph for one action."""

    def test_extracts_goals_entities_domain(self) -> None:
        g = _make_sectioned_graph(
            action="I want a job",
            goals=["find job", "learn"],
            entities=["resume", "laptop"],
            emotional_valence=["hopeful"],
            temporal_scope=["future"],
            field="work",
        )
        rf = extract_reference_frame_for_action(g, "I want a job")
        assert rf["goals"] == ["find job", "learn"]
        assert rf["entities"] == ["resume", "laptop"]
        assert rf["emotional_valence"] == ["hopeful"]
        assert rf["temporal_scope"] == ["future"]
        assert rf["field"] == "work"

    def test_field_empty_when_no_field_section(self) -> None:
        g = _make_sectioned_graph(
            action="Do something",
            goals=[],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="",
        )
        rf = extract_reference_frame_for_action(g, "Do something")
        assert rf["field"] == ""


class TestQueryFieldWeights:
    """Test query-adaptive field weights."""

    def test_goals_only_query_gives_goals_dominant_weight(self) -> None:
        query_rf = {
            "goals": ["find job", "learn"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "",
        }
        w = _query_field_weights(query_rf)
        assert w["goals"] > 0.5
        assert w["entities"] == 0.0
        assert w["field"] == 0.0
        assert abs(sum(w.values()) - 1.0) < 1e-9

    def test_empty_query_uses_uniform_weights(self) -> None:
        query_rf = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "",
        }
        w = _query_field_weights(query_rf)
        assert abs(sum(w.values()) - 1.0) < 1e-9
        # field + 5 list domains (constraints included) -> uniform 1/6
        assert all(abs(w[k] - 1.0 / 6.0) < 1e-9 for k in w)


class TestReferenceFrameSimilarity:
    """Test similarity scoring (cosine over embeddings)."""

    def test_field_match_increases_score(self) -> None:
        empty = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "",
        }
        q_embs = empty.copy()
        a1_embs = empty.copy()
        a2_embs = empty.copy()
        q = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        }
        a1 = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        }
        a2 = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "personal",
        }
        assert reference_frame_similarity(
            q, a1, q_embs, a1_embs
        ) > reference_frame_similarity(q, a2, q_embs, a2_embs)

    def test_identical_vectors_scores_high(self) -> None:
        vec = [0.1, 0.2, 0.3]
        q_embs = {
            "goals": [vec],
            "entities": [vec],
            "emotional_valence": [vec],
            "temporal_scope": [vec],
        }
        a_embs = {
            "goals": [vec],
            "entities": [vec],
            "emotional_valence": [vec],
            "temporal_scope": [vec],
        }
        rf = {
            "goals": ["g"],
            "entities": ["e"],
            "emotional_valence": ["v"],
            "temporal_scope": ["t"],
            "field": "work",
        }
        score = reference_frame_similarity(rf, rf, q_embs, a_embs)
        assert score >= 0.9

    def test_idf_boost_gives_higher_score_for_rare_value(self) -> None:
        """Same cosine; rarer value in action gets higher score when idf_map set."""
        vec = [0.5, 0.5, 0.5]
        empty = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "",
        }
        q_embs = {**empty, "goals": [vec]}
        rf = {
            "goals": ["g"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "",
        }
        a_embs_rare = {**empty, "goals": [vec]}
        a_embs_common = {**empty, "goals": [vec]}
        idf_map = {"rare_goal": 2.0, "common_goal": 0.2}
        action_rf_rare = {**rf, "goals": ["rare_goal"]}
        action_rf_common = {**rf, "goals": ["common_goal"]}
        query_weights = _query_field_weights({**rf, "goals": ["some goal"]})

        score_rare = reference_frame_similarity(
            rf,
            action_rf_rare,
            q_embs,
            a_embs_rare,
            query_weights=query_weights,
            idf_map=idf_map,
            n_actions=10,
        )
        score_common = reference_frame_similarity(
            rf,
            action_rf_common,
            q_embs,
            a_embs_common,
            query_weights=query_weights,
            idf_map=idf_map,
            n_actions=10,
        )
        assert score_rare > score_common


class TestRetrieveActions:
    """Test retrieve_actions with embedder (cosine over embeddings)."""

    async def test_returns_action_with_overlapping_entities_and_field(self) -> None:
        g1 = _make_sectioned_graph(
            action="I'm looking for a job",
            goals=["find job"],
            entities=["resume", "laptop", "job posting"],
            emotional_valence=["uncertain"],
            temporal_scope=["future"],
            field="work",
        )
        g2 = _make_sectioned_graph(
            action="I want to learn guitar",
            goals=["learn new skill"],
            entities=["guitar", "music stand"],
            emotional_valence=["excited"],
            temporal_scope=["future"],
            field="personal",
        )
        graph = _merge_graphs(g1, g2)
        _attach_embeddings(graph, [0.5, 0.5, 0.5])
        query_rf = {
            "goals": ["find job"],
            "entities": ["resume", "job"],
            "emotional_valence": ["uncertain"],
            "temporal_scope": ["future"],
            "field": "work",
        }
        result = await retrieve_actions(graph, query_rf, MockEmbedder(), top_k=1)
        logger.info("Query: {}", query_rf)
        logger.info("Retrieved: {}", result)
        assert result == ["I'm looking for a job"]

    async def test_empty_graph_returns_empty_list(self) -> None:
        graph = nx.Graph()
        result = await retrieve_actions(
            graph,
            {
                "goals": [],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "field": "",
            },
            MockEmbedder(),
            top_k=1,
        )
        assert result == []

    async def test_query_rf_no_overlap_still_returns_top_k_by_score(self) -> None:
        g = _make_sectioned_graph(
            action="Only action",
            goals=["g"],
            entities=["e"],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        )
        _attach_embeddings(g, [0.5, 0.5, 0.5])
        query_rf = {
            "goals": ["x"],
            "entities": ["y"],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "personal",
        }
        result = await retrieve_actions(g, query_rf, MockEmbedder(), top_k=1)
        assert result == ["Only action"]

    async def test_top_k_returns_multiple_when_requested(self) -> None:
        g1 = _make_sectioned_graph("Action A", ["g1"], ["e1"], [], [], "work")
        g2 = _make_sectioned_graph("Action B", ["g2"], ["e2"], [], [], "work")
        graph = _merge_graphs(g1, g2)
        _attach_embeddings(graph, [0.5, 0.5, 0.5])
        query_rf = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        }
        result = await retrieve_actions(graph, query_rf, MockEmbedder(), top_k=2)
        assert len(result) == 2
        assert set(result) == {"Action A", "Action B"}

    async def test_recent_memory_ranks_higher(self) -> None:
        """Newer memory should score higher than older one when similarity is equal."""
        now = datetime.now(UTC)
        g1 = _make_sectioned_graph("Old action", ["goal"], ["entity"], [], [], "work")
        g2 = _make_sectioned_graph(
            "Recent action", ["goal"], ["entity"], [], [], "work"
        )
        graph = _merge_graphs(g1, g2)
        _attach_embeddings(graph, [0.5, 0.5, 0.5])
        # set identical salience but different created_at (1 year vs 1 hour apart)
        graph.nodes["Old action"]["salience"] = 0.5
        graph.nodes["Old action"]["retrieval_count"] = 0
        graph.nodes["Old action"]["created_at"] = now - timedelta(days=365)
        graph.nodes["Recent action"]["salience"] = 0.5
        graph.nodes["Recent action"]["retrieval_count"] = 0
        graph.nodes["Recent action"]["created_at"] = now - timedelta(hours=1)
        query_rf = {
            "goals": ["goal"],
            "entities": ["entity"],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        }
        result = await retrieve_actions(
            graph, query_rf, MockEmbedder(), top_k=2, half_life_hours=168.0
        )
        assert result[0] == "Recent action"
        assert result[1] == "Old action"

    async def test_confidence_affects_ranking(self) -> None:
        """ADR-017: the NetworkX path resolves provenance node attrs with the
        same rule as the store path — corroboration wins a near-tie; a node
        without the attribute stays neutral."""
        now = datetime.now(UTC)
        g1 = _make_sectioned_graph("Doubted action", ["goal"], ["entity"], [], [], "w")
        g2 = _make_sectioned_graph("Trusted action", ["goal"], ["entity"], [], [], "w")
        graph = _merge_graphs(g1, g2)
        _attach_embeddings(graph, [0.5, 0.5, 0.5])
        for node in ("Doubted action", "Trusted action"):
            graph.nodes[node]["salience"] = 0.5
            graph.nodes[node]["retrieval_count"] = 0
            graph.nodes[node]["created_at"] = now
        graph.nodes["Doubted action"]["provenance"] = {"confidence": 0.1}
        graph.nodes["Trusted action"]["provenance"] = {"evidence_count": 9}
        query_rf = {
            "goals": ["goal"],
            "entities": ["entity"],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "w",
        }
        result = await retrieve_actions(graph, query_rf, MockEmbedder(), top_k=2)
        assert result == ["Trusted action", "Doubted action"]

    async def test_decay_disabled_no_age_penalty(self) -> None:
        """With half_life_hours=None, memory age does not affect ranking."""
        now = datetime.now(UTC)
        g1 = _make_sectioned_graph("Old action", ["goal"], ["entity"], [], [], "work")
        g2 = _make_sectioned_graph(
            "Recent action", ["goal"], ["entity"], [], [], "work"
        )
        graph = _merge_graphs(g1, g2)
        _attach_embeddings(graph, [0.5, 0.5, 0.5])
        graph.nodes["Old action"]["salience"] = 0.5
        graph.nodes["Old action"]["retrieval_count"] = 0
        graph.nodes["Old action"]["created_at"] = now - timedelta(days=365)
        graph.nodes["Recent action"]["salience"] = 0.5
        graph.nodes["Recent action"]["retrieval_count"] = 0
        graph.nodes["Recent action"]["created_at"] = now - timedelta(hours=1)
        query_rf = {
            "goals": ["goal"],
            "entities": ["entity"],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        }
        result = await retrieve_actions(
            graph, query_rf, MockEmbedder(), top_k=2, half_life_hours=None
        )
        # Both should appear (no ordering constraint — equal scores, either first)
        assert set(result) == {"Old action", "Recent action"}


class TestLongTermMemoryRetrieve:
    """Test LongTermMemory.retrieve with embedder and query_reference_frame."""

    async def test_retrieve_with_passed_query_rf(self) -> None:
        ltm = LongTermMemory()
        g = _make_sectioned_graph(
            action="Stored action about work",
            goals=["deliver"],
            entities=["project"],
            emotional_valence=[],
            temporal_scope=["present"],
            field="work",
        )
        _attach_embeddings(g, [0.5, 0.5, 0.5])
        ltm.graph = g
        query_rf = {
            "goals": ["deliver"],
            "entities": ["project"],
            "emotional_valence": [],
            "temporal_scope": ["present"],
            "field": "work",
        }
        result = await ltm.retrieve(
            "any query", MockEmbedder(), top_k=1, query_reference_frame=query_rf
        )
        assert result == ["Stored action about work"]

    async def test_retrieve_empty_graph_returns_empty(self) -> None:
        ltm = LongTermMemory()
        result = await ltm.retrieve(
            "query",
            MockEmbedder(),
            top_k=1,
            query_reference_frame={
                "goals": [],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": [],
                "field": "",
            },
        )
        assert result == []
