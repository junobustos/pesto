from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import networkx as nx
from loguru import logger

# Node type attribute (used by encoder and LTM)
NODE_TYPE_ATTR = "node_type"
# Embedding on value nodes (list[float]); set at encode, used for cosine at retrieval
EMBEDDING_ATTR = "embedding"
NODE_TYPES = {
    "action": "action",
    "section": "section",
    "value": "value",
}
NODE_TYPE_ACTION = NODE_TYPES["action"]
NODE_TYPE_SECTION = NODE_TYPES["section"]
NODE_TYPE_VALUE = NODE_TYPES["value"]

if TYPE_CHECKING:
    from ..memory_base.schemas import Memory
    from .store import MemoryStore, ValueEmbeddingsByDomain


def _nodes_within_k_hops(graph: nx.Graph, source: str, k: int = 2) -> set:
    """Nodes within k hops of source (excluding source), BFS. Any node type."""
    if source not in graph or k < 1:
        return set()
    out = {source}
    frontier = {source}
    for _ in range(k):
        next_frontier = set()
        for n in frontier:
            for neighbor in graph.neighbors(n):
                if neighbor not in out:
                    out.add(neighbor)
                    next_frontier.add(neighbor)
        frontier = next_frontier
    out.discard(source)
    return out


def connect_actions_within_k_hops(graph: nx.Graph, k: int = 2) -> None:
    """Add edges between action nodes within k hops. Mutates graph in place.

    Same two-hop logic as LongTermMemory.add() on an existing graph
    (e.g. one built manually or by merging sectioned graphs). Actions that share values
    or are reachable via section/value paths get connected.
    """
    for node_id, node_type in graph.nodes(data=NODE_TYPE_ATTR):
        if node_type != NODE_TYPE_ACTION:
            continue
        within_k = _nodes_within_k_hops(graph, node_id, k=k)
        for other in within_k:
            if (
                other != node_id
                and graph.nodes[other].get(NODE_TYPE_ATTR) == NODE_TYPE_ACTION
            ):
                graph.add_edge(node_id, other)


class LongTermMemory:
    def __init__(
        self,
        *,
        store: "MemoryStore | None" = None,
        tenant_id: str = "default",
        agent_id: str = "default",
        llm_client=None,
    ):
        self.store = store
        self.tenant_id = tenant_id
        self.agent_id = agent_id
        self._llm_client = llm_client
        # In-memory graph for the no-store path and graph-only tests.
        self.graph = nx.Graph()

    async def retrieve(
        self,
        query: str,
        embedder,
        top_k: int = 1,
        *,
        query_reference_frame=None,
        namespace_id: str | None = None,
        half_life_hours: float | None = 168.0,
        session_id: str | None = None,
    ) -> list[str]:
        """Top-k actions. Store: domain activation + voting.
        No store: in-memory NetworkX retrieval (namespace_id not supported).
        Pass namespace_id to query across all agents in a shared namespace.
        Pass half_life_hours=None to disable temporal decay.
        Pass session_id to correlate the query log with the client session
        (LIT-039)."""
        if query_reference_frame is not None:
            q_rf = (
                query_reference_frame.to_dict()
                if hasattr(query_reference_frame, "to_dict")
                else query_reference_frame
            )
        else:
            from ..reference_frame import generate_reference_frame

            q_rf = (
                await generate_reference_frame(query, llm_client=self._llm_client)
            ).to_dict()

        if self.store is not None:
            from .activation_retrieval import retrieve_by_activation

            logger.info("Query: {}", query)
            logger.info("Query RF: {}", q_rf)
            effective_agent_id = None if namespace_id is not None else self.agent_id
            result = await retrieve_by_activation(
                self.store,
                self.tenant_id,
                q_rf,
                embedder,
                top_k=top_k,
                agent_id=effective_agent_id,
                namespace_id=namespace_id,
                half_life_hours=half_life_hours,
                query_text=query,
                query_agent_id=self.agent_id,
                query_session_id=session_id,
            )
            logger.info("Retrieved: {}", result)
            return result

        if namespace_id is not None:
            raise ValueError("namespace_id requires a store backend")

        from .retrieval import retrieve_actions

        if self.graph.number_of_nodes() == 0:
            return []
        logger.info("Query: {}", query)
        logger.info("Query RF: {}", q_rf)
        result = await retrieve_actions(
            self.graph, q_rf, embedder, top_k=top_k, half_life_hours=half_life_hours
        )
        logger.info("Retrieved: {}", result)
        return result

    async def retrieve_with_ids(
        self,
        query: str,
        embedder,
        top_k: int = 1,
        *,
        query_reference_frame=None,
        namespace_id: str | None = None,
        half_life_hours: float | None = 168.0,
        session_id: str | None = None,
        trace=None,
    ) -> list[dict]:
        """Top-k memories as [{"id": int, "text": str}, ...]. Store path only.

        Returns an empty list when no store is configured (in-memory path has no IDs).
        Pass namespace_id to query across all agents in a shared namespace.
        Pass session_id to correlate the query log with the client session
        (LIT-039). Pass an ``activation_retrieval.RetrievalTrace`` as ``trace``
        to record the ranking pass (ADR-019) — observation only, never alters
        results.
        """
        if self.store is None:
            return []

        if query_reference_frame is not None:
            q_rf = (
                query_reference_frame.to_dict()
                if hasattr(query_reference_frame, "to_dict")
                else query_reference_frame
            )
        else:
            from ..reference_frame import generate_reference_frame

            q_rf = (
                await generate_reference_frame(query, llm_client=self._llm_client)
            ).to_dict()

        from .activation_retrieval import retrieve_by_activation_with_ids

        logger.info("Query (with_ids): {}", query)
        logger.info("Query RF: {}", q_rf)
        effective_agent_id = None if namespace_id is not None else self.agent_id
        result = await retrieve_by_activation_with_ids(
            self.store,
            self.tenant_id,
            q_rf,
            embedder,
            top_k=top_k,
            agent_id=effective_agent_id,
            namespace_id=namespace_id,
            half_life_hours=half_life_hours,
            query_text=query,
            query_agent_id=self.agent_id,
            query_session_id=session_id,
            trace=trace,
        )
        logger.info("Retrieved (with_ids): {}", result)
        return result

    async def add(
        self,
        memory: "Memory",
        value_embeddings_by_domain: "ValueEmbeddingsByDomain",
        *,
        encoded_graph: nx.Graph | None = None,
        salience: float = 0.5,
        namespace_id: str | None = None,
        text_embedding: list[float] | None = None,
        topic_id: int | None = None,
    ) -> dict | None:
        """Add a memory to persistent storage and/or the local in-memory graph.

        Both paths can be active simultaneously — the store handles durable
        Postgres retrieval while the in-memory graph supports local dev and
        visualization without any infrastructure.

        Returns the store's audit info ({action_id, links_created,
        linked_action_ids} — LIT-039) or None in no-store mode.
        """
        # if there is a store (persistent memory), persist to Postgres
        info = None
        if self.store is not None:
            store_kwargs = {
                "salience": salience,
                "namespace_id": namespace_id,
                "text_embedding": text_embedding,
            }
            if topic_id is not None:
                store_kwargs["topic_id"] = topic_id
            info = await self.store.add_memory(
                self.tenant_id,
                self.agent_id,
                memory,
                value_embeddings_by_domain,
                **store_kwargs,
            )

        # if there is an encoded graph (local memory), merge it into the LTM graph
        # and wire two-hop links so actions that share values become associated
        if encoded_graph is not None:
            self.graph.add_nodes_from(encoded_graph.nodes(data=True))
            self.graph.add_edges_from(encoded_graph.edges())
            for node_id, node_type in encoded_graph.nodes(data=NODE_TYPE_ATTR):
                if node_type != NODE_TYPE_ACTION:
                    continue
                self.graph.nodes[node_id]["salience"] = salience
                self.graph.nodes[node_id]["retrieval_count"] = 0
                self.graph.nodes[node_id]["created_at"] = datetime.now(UTC)
                # Raw provenance payload (ADR-017); resolved to effective
                # confidence at scoring time, same as the store path.
                self.graph.nodes[node_id]["provenance"] = (
                    memory.provenance.model_dump()
                    if memory.provenance is not None
                    else None
                )
                # connect this new action to any action reachable within two hops
                # (i.e. actions that share a value node = same entity, goal, etc.)
                within_two = _nodes_within_k_hops(self.graph, node_id, k=2)
                for other in within_two:
                    if (
                        other != node_id
                        and self.graph.nodes[other].get(NODE_TYPE_ATTR)
                        == NODE_TYPE_ACTION
                    ):
                        self.graph.add_edge(node_id, other)
        return info
