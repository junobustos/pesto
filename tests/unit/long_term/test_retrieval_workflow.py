"""Validated retrieval workflow: premade graph, two queries, exact expected order.

Uses LocalEmbedder (no Gemini). Value nodes embedded and attached; query RFs
embedded at retrieval time.
"""

import networkx as nx
from loguru import logger

from pesto_core.embed import Embedder, LocalEmbedder
from pesto_core.long_term import connect_actions_within_k_hops
from pesto_core.long_term.memory import EMBEDDING_ATTR, NODE_TYPE_ATTR, NODE_TYPES
from pesto_core.long_term.retrieval import retrieve_actions


def _make_sectioned_graph(
    action: str,
    goals: list[str],
    entities: list[str],
    emotional_valence: list[str],
    temporal_scope: list[str],
    field: str,
) -> nx.Graph:
    """Build encoder-style graph for one memory (self-contained for workflow test)."""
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


async def _attach_embeddings_with_embedder(graph: nx.Graph, embedder: Embedder) -> None:
    """Embed all value nodes with the given embedder and set EMBEDDING_ATTR on each."""
    value_nodes = [
        n for n in graph if graph.nodes[n].get(NODE_TYPE_ATTR) == NODE_TYPES["value"]
    ]
    if not value_nodes:
        return
    vectors = await embedder.embed_batch(value_nodes)
    for node, vec in zip(value_nodes, vectors):
        graph.nodes[node][EMBEDDING_ATTR] = list(vec)


# --- Three memories from example_dev flow ---

ACTION_JOB = "I'm looking for another job in the tech industry, what should I do?"
ACTION_BORING_ENG = (
    "I feel like software engineering is so boring and I want to do something else."
)
ACTION_PIZZA = "I love pineapple on pizza!"

MEMORIES = [
    {
        "action": ACTION_JOB,
        "goals": ["find a new job", "career advice"],
        "entities": ["tech industry", "job"],
        "emotional_valence": ["determined", "uncertain"],
        "temporal_scope": ["present", "future"],
        "field": "work",
    },
    {
        "action": ACTION_BORING_ENG,
        "goals": ["career change", "find interesting work"],
        "entities": ["software engineering"],
        "emotional_valence": ["boredom", "dissatisfaction"],
        "temporal_scope": ["present", "future"],
        "field": "work",
    },
    {
        "action": ACTION_PIZZA,
        "goals": ["expressing a preference", "sharing an opinion"],
        "entities": ["pineapple", "pizza"],
        "emotional_valence": ["positive", "enthusiastic"],
        "temporal_scope": ["present"],
        "field": "personal",
    },
]

QUERY_STR_CODER = "I'm not a great coder or engineer."
QUERY_STR_EAT = "What should I eat tonight?"

QUERY_RF_CODER = {
    "goals": ["setting expectations", "self-assessment"],
    "entities": ["coder", "engineer"],
    "emotional_valence": ["humility", "insecurity"],
    "temporal_scope": ["present"],
    "field": "work",
}
QUERY_RF_EAT = {
    "goals": ["decide on a meal", "find food options"],
    "entities": ["food"],
    "emotional_valence": ["neutral"],
    "temporal_scope": ["future"],
    "field": "personal",
}


async def _build_workflow_graph(embedder: Embedder) -> nx.Graph:
    """Build graph of three memories, attach embeddings, two-hop link like LTM.add."""
    graphs = [
        _make_sectioned_graph(
            m["action"],
            m["goals"],
            m["entities"],
            m["emotional_valence"],
            m["temporal_scope"],
            m["field"],
        )
        for m in MEMORIES
    ]
    graph = _merge_graphs(*graphs)
    connect_actions_within_k_hops(graph, k=2)
    await _attach_embeddings_with_embedder(graph, embedder)
    return graph


class TestValidatedRetrievalWorkflow:
    """Retrieval pipeline returns expected order with local embeddings built in test."""

    async def test_coder_engineer_query_retrieves_boring_eng_then_job_search(
        self,
    ) -> None:
        embedder = LocalEmbedder()
        graph = await _build_workflow_graph(embedder)
        result = await retrieve_actions(graph, QUERY_RF_CODER, embedder, top_k=2)
        logger.info("Query str: {}", QUERY_STR_CODER)
        logger.info("Query RF: {}", QUERY_RF_CODER)
        logger.info("Retrieved: {}", result)
        assert result == [ACTION_BORING_ENG, ACTION_JOB], (
            f"Expected [boring_eng, job_search], got {result}"
        )

    async def test_eat_tonight_query_retrieves_pizza_then_job_search(self) -> None:
        embedder = LocalEmbedder()
        graph = await _build_workflow_graph(embedder)
        result = await retrieve_actions(graph, QUERY_RF_EAT, embedder, top_k=2)
        logger.info("Query str: {}", QUERY_STR_EAT)
        logger.info("Query RF: {}", QUERY_RF_EAT)
        logger.info("Retrieved: {}", result)
        assert result == [ACTION_PIZZA, ACTION_JOB], (
            f"Expected [pizza, job_search], got {result}"
        )
