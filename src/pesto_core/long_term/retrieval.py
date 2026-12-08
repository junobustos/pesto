"""Retrieval: query-as-memory; match reference frames via cosine over embeddings."""

from __future__ import annotations

import math

import networkx as nx

from pesto_core.embed import Embedder
from pesto_core.reference_frame import DOMAINS, ReferenceFrame

from ._utils import mean_vector as _mean_vector
from .memory import EMBEDDING_ATTR, NODE_TYPE_ATTR, NODE_TYPES
from .salience import (
    confidence_multiplier,
    resolve_confidence,
    salience_multiplier,
    temporal_decay,
)

REF_SECTION_NAMES = tuple(ReferenceFrame().model_dump().keys())
IDF_BOOST_ALPHA = 0.3
N_FIELDS = 1 + len(DOMAINS)  # field + domains


def _query_field_weights(query_rf: dict) -> dict[str, float]:
    """Weights per field from query RF (populated fields get more weight). Sum to 1."""
    raw: dict[str, float] = {}
    d = str(query_rf.get("field") or "").strip()
    raw["field"] = 1.0 if d else 0.0
    for key in DOMAINS:
        vals = query_rf.get(key) or []
        if not isinstance(vals, list):
            vals = [vals]
        raw[key] = float(len([x for x in vals if x is not None and str(x).strip()]))
    total = sum(raw.values())
    if total <= 0:
        return {f: 1.0 / N_FIELDS for f in ("field",) + DOMAINS}
    return {k: v / total for k, v in raw.items()}


def _value_action_counts(graph: nx.Graph, action_nodes: list) -> dict[str, int]:
    """For each value node, count how many actions (from action_nodes) contain it."""
    action_set = set(action_nodes)
    counts: dict[str, int] = {}
    for node in graph:
        if graph.nodes[node].get(NODE_TYPE_ATTR) != NODE_TYPES["value"]:
            continue
        n_actions = sum(1 for n in graph.neighbors(node) if n in action_set)
        if n_actions > 0:
            counts[node] = n_actions
    return counts


def _idf_map(graph: nx.Graph, action_nodes: list) -> dict[str, float]:
    """IDF per value: log(1 + N_actions / (1 + count)). Higher for rarer values."""
    counts = _value_action_counts(graph, action_nodes)
    n = len(action_nodes)
    if n <= 0:
        return {}
    return {v: math.log(1.0 + n / (1.0 + c)) for v, c in counts.items()}


def extract_reference_frame_for_action(
    graph: nx.Graph,
    action_node: str,
) -> dict:
    """Extract RF for action. Keys REF_SECTION_NAMES; list fields = value labels."""
    out = {
        section_name: "" if section_name == "field" else []
        for section_name in REF_SECTION_NAMES
    }
    value_nodes = (
        [
            n
            for n in graph.neighbors(action_node)
            if graph.nodes[n].get(NODE_TYPE_ATTR) == NODE_TYPES["value"]
        ]
        if action_node in graph
        else []
    )
    for section_name in REF_SECTION_NAMES:
        if section_name not in graph:
            continue
        section_neighbors = set(graph.neighbors(section_name))
        labels = [v for v in value_nodes if v in section_neighbors]
        if section_name == "field":
            out["field"] = labels[0] if len(labels) == 1 else ""
        else:
            out[section_name] = list(labels)
    return out


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity (0-1). Returns 0 if either norm is zero."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    cos = dot / (norm_a * norm_b)
    return max(0.0, min(1.0, cos))


async def _embed_query_rf(
    query_rf: dict, embedder: Embedder
) -> dict[str, list[list[float]]]:
    """Embed each list-field of the query RF.

    The query goes through the same embedding pipeline as stored memories so
    cosine similarity at scoring time is a fair apples-to-apples comparison.
    """
    out: dict[str, list[list[float]]] = {}
    for key in DOMAINS:
        raw = query_rf.get(key) or []
        if not isinstance(raw, list):
            raw = [raw]
        texts = [str(x).strip() for x in raw if x is not None and str(x).strip()]
        if not texts:
            out[key] = []
        else:
            out[key] = await embedder.embed_batch(texts)
    return out


def get_reference_frame_embeddings(
    graph: nx.Graph, action_rf: dict
) -> dict[str, list[list[float]]]:
    """Per-section embeddings for action RF from EMBEDDING_ATTR on value nodes."""
    out: dict[str, list[list[float]]] = {}
    for key in DOMAINS:
        labels = action_rf.get(key) or []
        if not isinstance(labels, list):
            labels = [labels]
        vectors = []
        for s in (str(x).strip() for x in labels if x is not None and str(x).strip()):
            vec = graph.nodes.get(s, {}).get(EMBEDDING_ATTR)
            if vec is not None:
                vectors.append(list(vec))
        out[key] = vectors
    return out


def reference_frame_similarity(
    query_rf: dict,
    action_rf: dict,
    query_embeddings: dict[str, list[list[float]]],
    action_embeddings: dict[str, list[list[float]]],
    *,
    query_weights: dict[str, float] | None = None,
    idf_map: dict[str, float] | None = None,
    n_actions: int = 0,
) -> float:
    """
    Return a score 0–1 for how well one stored action matches the search query.

    Story (where things come from and why we do each step):

    We compare two reference frames: the query (what the user is looking for) and
    one action's frame (one memory we might return). We need a single number so
    we can rank actions. Callers pass in the raw frames (query_rf, action_rf) and
    precomputed per-field embeddings (query_embeddings, action_embeddings from
    _embed_query_rf and get_reference_frame_embeddings) so we don't re-embed
    when scoring many actions.

    1. Field weights: We don't treat all fields equally. If the query only
       mentions goals, we care more about goal overlap. Weights come from
       _query_field_weights(query_rf), or the caller can pass query_weights
       (e.g. retrieve_actions does this once and reuses for every action).

    2. Field: The only non-list attribute (work/personal/social). We match it
       exactly: 1.0 if query and action field match, 0.0 otherwise. No embeddings.

    3. Domains (goals, entities, emotional_valence, temporal_scope): For each
       field we have a bag of text values; each value has an embedding. We
       average the query's embeddings and the action's embeddings for that field,
       then take cosine similarity of the two mean vectors. That gives a 0–1
       "how aligned is this field" score. Optionally we boost that score when the
       action's values are rare across all actions (idf_map, n_actions): rare
       values are more distinctive, so a match on "work" when most memories are
       "personal" should count more.

    4. Final score: We take a weighted sum: weight[field] * field_score plus
       weight[domain] * list_score for each domain. So the returned value is
       one number between 0 and 1 that reflects how well the action matches the
       query, with query-adaptive importance per field and optional IDF boost.
    """
    # Prioritize fields the query used (e.g. goals-heavy query → rank by goal overlap).
    weights = (
        query_weights if query_weights is not None else _query_field_weights(query_rf)
    )

    # Field: same category gets full credit, different gets none; no embeddings.
    q_field = str(query_rf.get("field") or "").strip().lower()
    a_field = str(action_rf.get("field") or "").strip().lower()
    score_field = 1.0 if q_field and q_field == a_field else 0.0

    # Per domain: alignment score; boost when action's values are rare (distinctive).
    list_scores: dict[str, float] = {}
    for key in DOMAINS:
        q_embs = query_embeddings.get(key) or []
        a_embs = action_embeddings.get(key) or []
        mean_q = _mean_vector(q_embs)
        mean_a = _mean_vector(a_embs)
        if mean_q is not None and mean_a is not None:
            raw = _cosine(mean_q, mean_a)
        else:
            raw = 0.0
        # Boost when action values are rare across the graph.
        if idf_map is not None and n_actions > 0:
            labels = action_rf.get(key) or []
            if not isinstance(labels, list):
                labels = [labels]
            labels = [
                str(x).strip() for x in labels if x is not None and str(x).strip()
            ]
            if labels:
                default_idf = math.log(1.0 + n_actions)
                mean_idf = sum(idf_map.get(v, default_idf) for v in labels) / len(
                    labels
                )
                raw = raw * (1.0 + IDF_BOOST_ALPHA * mean_idf)
        list_scores[key] = raw

    # Combine into one rankable score using the chosen field weights.
    return weights["field"] * score_field + sum(
        weights[k] * list_scores[k] for k in DOMAINS
    )


async def retrieve_actions(
    graph: nx.Graph,
    query_rf: dict,
    embedder: Embedder,
    top_k: int = 1,
    half_life_hours: float | None = 168.0,
) -> list[str]:
    """Top-k action labels by RF similarity (cosine). query_rf: goals, entities,
    emotional_valence, temporal_scope, field."""
    if graph.number_of_nodes() == 0:
        return []
    action_nodes = [
        n for n, t in graph.nodes(data=NODE_TYPE_ATTR) if t == NODE_TYPES["action"]
    ]
    if not action_nodes:
        return []

    # embed the query RF once and reuse embeddings across all action comparisons
    query_embeddings = await _embed_query_rf(query_rf, embedder)
    # weights are query-adaptive: fields the query actually uses get more influence
    query_weights = _query_field_weights(query_rf)
    # IDF boosts rare values — unusual entity matches count more than common ones
    idf_map = _idf_map(graph, action_nodes)
    n_actions = len(action_nodes)

    # score every action in the graph against the query reference frame
    scored: list[tuple[float, str]] = []
    for action_node in action_nodes:
        action_rf = extract_reference_frame_for_action(graph, action_node)
        action_embeddings = get_reference_frame_embeddings(graph, action_rf)
        score = reference_frame_similarity(
            query_rf,
            action_rf,
            query_embeddings,
            action_embeddings,
            query_weights=query_weights,
            idf_map=idf_map,
            n_actions=n_actions,
        )
        # apply salience + rehearsal + confidence + temporal decay multipliers
        # from node attributes — the same stack, constants, and resolution
        # rule as the store path (ADR-017: both paths must match)
        sal = graph.nodes[action_node].get("salience", 0.5)
        ret_count = graph.nodes[action_node].get("retrieval_count", 0)
        created_at = graph.nodes[action_node].get("created_at")
        confidence = resolve_confidence(graph.nodes[action_node].get("provenance"))
        pinned = bool(graph.nodes[action_node].get("pinned"))
        decay = (
            1.0
            if pinned
            else temporal_decay(created_at, half_life_hours=half_life_hours)
        )
        score *= (
            salience_multiplier(sal, ret_count)
            * confidence_multiplier(confidence)
            * decay
        )
        scored.append((score, action_node))
    scored.sort(key=lambda x: (-x[0], x[1]))

    # rehearsal: increment retrieval_count on winning action nodes
    for _, action_node in scored[:top_k]:
        cur = graph.nodes[action_node].get("retrieval_count", 0)
        graph.nodes[action_node]["retrieval_count"] = cur + 1

    return [label for _, label in scored[:top_k]]
