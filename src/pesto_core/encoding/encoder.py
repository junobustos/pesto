from __future__ import annotations

import networkx as nx
from loguru import logger

from ..embed import Embedder
from ..long_term.memory import (
    EMBEDDING_ATTR,
    NODE_TYPE_ATTR,
    NODE_TYPES,
    LongTermMemory,
)
from ..long_term.salience import compute_salience
from ..memory_base.schemas import Memory
from ..reference_frame.schemas import DOMAINS
from .resolution import resolve_reference_frame


class Encoder:
    def __init__(self):
        pass

    async def encode(
        self,
        memory: Memory,
        long_term_memory: LongTermMemory,
        embedder: Embedder,
        *,
        namespace_id: str | None = None,
        topic_id: int | None = None,
    ) -> dict | None:
        """Encode memory to graph and LTM.

        Single embedding pass; precomputed embeddings to store.

        Returns audit info for the add_events trail (LIT-039) —
        {action_id, links_created, linked_action_ids, salience} — or None in
        no-store mode.
        """
        # convert memory to a dictionary to get the action and reference frame
        memory_dict = memory.to_dict()

        # get the action and reference frame from the dictionary
        action = memory_dict["action"]
        reference_frame = memory_dict["reference_frame"] or {}

        # LIT-043: converge values on meaning before anything is embedded or
        # persisted — paraphrases of already-stored values adopt the stored
        # spelling (which also makes exact-string link creation fire). No-op
        # in no-store mode.
        reference_frame = await resolve_reference_frame(
            reference_frame,
            long_term_memory,
            embedder,
            namespace_id=namespace_id,
        )

        # create the sectioned graph — action at center, RF sections as dense subgraphs
        graph = self.create_sectioned_graph(action, reference_frame)
        logger.info("Graph nodes: {}", list(graph.nodes()))

        # get the value nodes from the graph
        # values are the nodes that are not action or section nodes
        value_nodes = [
            n for n, t in graph.nodes(data=NODE_TYPE_ATTR) if t == NODE_TYPES["value"]
        ]

        # embed the whole action sentence + all value nodes in a single batch
        # pass — embeddings are precomputed here and reused throughout; we
        # never re-embed at retrieval time. The action's gist embedding powers
        # the capped whole-text vote in activation retrieval (ADR-013).
        vectors = await embedder.embed_batch([action] + value_nodes)
        text_embedding = list(vectors[0])

        # attach embeddings so retrieval can do cosine similarity in-graph
        for node, vec in zip(value_nodes, vectors[1:]):
            graph.nodes[node][EMBEDDING_ATTR] = vec

        # build the domain → [(value_str, embedding)] map for the persistent store;
        # only value nodes that sit under a domain section node are included
        value_embeddings_by_domain: dict[str, list[tuple[str, list[float]]]] = {}
        for domain in DOMAINS:
            value_embeddings_by_domain[domain] = []
            if domain not in graph:
                continue
            for node in graph.neighbors(domain):
                if graph.nodes[node].get(NODE_TYPE_ATTR) == NODE_TYPES["value"]:
                    emb = graph.nodes[node].get(EMBEDDING_ATTR)
                    if emb is not None:
                        value_embeddings_by_domain[domain].append((node, list(emb)))

        # compute intrinsic salience from reference frame properties
        salience = compute_salience(reference_frame)

        # add the memory and precomputed value embeddings to long-term memory
        info = await long_term_memory.add(
            memory,
            value_embeddings_by_domain,
            encoded_graph=graph,
            salience=salience,
            namespace_id=namespace_id,
            text_embedding=text_embedding,
            topic_id=topic_id,
        )
        if info is None:
            return None
        return {**info, "salience": salience}

    def create_sectioned_graph(self, action: str, reference_frame: dict) -> nx.Graph:
        """
        Action at center; each RF section = dense subgraph. Section node → its values,
        not to action. Node types: action, section, value.
        """
        graph = nx.Graph()

        # the action is the root of the memory subgraph
        graph.add_node(action, **{NODE_TYPE_ATTR: NODE_TYPES["action"]})

        for section_name, section_values in reference_frame.items():
            # field is a single string; all other sections are lists of values
            if section_name == "field":
                nodes = [section_values] if section_values else []
            elif section_values is not None and section_values != []:
                nodes = list(section_values)
            else:
                nodes = []
            if not nodes:
                continue
            # section node bridges action to its values (e.g. "goals" → ["find job"])
            graph.add_node(section_name, **{NODE_TYPE_ATTR: NODE_TYPES["section"]})
            for node in nodes:
                graph.add_node(node, **{NODE_TYPE_ATTR: NODE_TYPES["value"]})
                graph.add_edge(action, node)
                graph.add_edge(section_name, node)
            # values within the same section are fully connected — they share context
            for i, a in enumerate(nodes):
                for b in nodes[i + 1 :]:
                    graph.add_edge(a, b)

        return graph
