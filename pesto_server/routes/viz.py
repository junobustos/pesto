"""Read-only visualization endpoints for the playground GUI (LIT-068).

Everything here composes existing store reads — no new query semantics, no
writes. Auth follows the ``routes/memories.py`` style: per-request
``Depends(authenticated_tenant)`` (the ``/viz`` prefix is outside the
middleware-auth path list in ``app.py``).
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from pesto_core.long_term.activation_retrieval import (
    ACTIVATION_COUNT_BONUS_ALPHA,
    ACTIVATION_POOL_SIZE,
    GIST_VOTE_WEIGHT,
    LINK_BONUS_ALPHA,
    TOPIC_CURRENT_GIST_BONUS,
    RetrievalTrace,
    rank_candidates,
)
from pesto_core.long_term.schema import DREAM_AGENT_SENTINEL

from ..access import require_namespace_access
from ..auth import get_bound_agent_id, require_acting_agent
from ..state import get_app_state
from .memories import _log, authenticated_tenant

router = APIRouter(prefix="/viz")

GRAPH_LIMIT_DEFAULT = 300
GRAPH_LIMIT_MAX = 2000
ADD_EVENTS_LIMIT_MAX = 500
EXPLAIN_CANDIDATES_MAX = 100


@router.get("/graph")
async def graph_export(
    agent_id: str | None = None,
    namespace_id: str | None = None,
    limit: int = GRAPH_LIMIT_DEFAULT,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Full graph for one scope: action nodes (with salience, lifecycle
    timestamps, and reference frame) plus ``action_links`` edges.

    Scope mirrors every other read: ``namespace_id`` set = the shared space
    (ACL-checked), else the agent's private memories. Newest ``limit`` actions;
    ``truncated`` flags a cut. Value nodes are derived client-side from ``rf``.
    """
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    state = get_app_state()
    limit = min(max(limit, 1), GRAPH_LIMIT_MAX)
    if namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, namespace_id, agent_id, "read"
        )
    effective_agent_id = None if namespace_id is not None else agent_id

    rows = await state.store.list_recent_actions(
        tenant_id,
        top_k=limit + 1,  # +1 to detect truncation without a COUNT query
        agent_id=effective_agent_id,
        namespace_id=namespace_id,
    )
    truncated = len(rows) > limit
    ids = [r[0] for r in rows[:limit]]

    subgraphs, metadata, linked = [], {}, {}
    if ids:
        subgraphs, metadata, linked = await asyncio.gather(
            state.store.get_action_subgraphs(tenant_id, ids),
            state.store.get_action_metadata(tenant_id, ids),
            state.store.get_linked_action_ids(
                tenant_id,
                ids,
                agent_id=effective_agent_id,
                namespace_id=namespace_id,
            ),
        )

    id_set = set(ids)
    nodes = []
    for sg in subgraphs:
        if sg["id"] not in id_set:
            continue
        # metadata tuples are (salience, retrieval_count, created_at,
        # last_retrieved_at, replayed_at, confidence); index defensively so a
        # future widening can't misalign hardcoded defaults.
        meta = metadata.get(sg["id"])
        created_at = meta[2] if meta else None
        last_retrieved_at = meta[3] if meta else None
        nodes.append(
            {
                "id": sg["id"],
                "text": sg["action_text"],
                "field": sg["field"],
                "salience": float(meta[0]) if meta else None,
                "retrieval_count": int(meta[1]) if meta else 0,
                "created_at": created_at.isoformat() if created_at else None,
                "last_retrieved_at": (
                    last_retrieved_at.isoformat() if last_retrieved_at else None
                ),
                "agent_id": sg["agent_id"],
                "namespace_id": (
                    str(sg["namespace_id"]) if sg["namespace_id"] else None
                ),
                "is_gist": sg["agent_id"] == DREAM_AGENT_SENTINEL,
                "rf": {
                    "goals": sg["goals"],
                    "entities": sg["entities"],
                    "emotional_valence": sg["emotional_valence"],
                    "temporal_scope": sg["temporal_scope"],
                    "constraints": sg["constraints"],
                },
            }
        )

    links = []
    seen: set[tuple[int, int]] = set()
    for aid, neighbor_ids in linked.items():
        for nid in neighbor_ids:
            pair = (min(aid, nid), max(aid, nid))
            if pair in seen or pair[0] not in id_set or pair[1] not in id_set:
                continue
            seen.add(pair)
            links.append({"source": pair[0], "target": pair[1]})

    asyncio.create_task(_log(tenant_id, "viz_graph", api_key_id))
    return {
        "scope": {
            "agent_id": effective_agent_id,
            "namespace_id": namespace_id,
        },
        "truncated": truncated,
        "nodes": nodes,
        "links": links,
    }


@router.get("/add-events")
async def add_events_feed(
    since_id: int = 0,
    limit: int = 100,
    order: str = "asc",
    agent_id: str | None = None,
    namespace_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Cursor feed over the ``add_events`` audit trail (LIT-039 write-side).

    Ascending ``id > since_id`` is the poll; ``order=desc&limit=1`` is the
    cursor bootstrap ("what is the current max id"). ``cursor`` echoes the
    highest id seen so the client can pass it straight back as ``since_id``.
    """
    tenant_id, api_key_id = auth
    state = get_app_state()
    limit = min(max(limit, 1), ADD_EVENTS_LIMIT_MAX)
    # Omitted agent_id stays an unscoped feed for a tenant-admin key (the
    # historical poll). A bound key that names no namespace is pinned to its
    # own agent so the omission cannot dump other agents' private events.
    # A mismatched agent_id is rejected. A namespace feed stays shared.
    bound = get_bound_agent_id()
    if agent_id is not None and agent_id.strip() != "":
        agent_id = require_acting_agent(agent_id)
    elif bound is not None and namespace_id is None:
        agent_id = bound
    else:
        agent_id = None
    events = await state.store.list_add_events(
        tenant_id,
        since_id=since_id,
        limit=limit,
        descending=order == "desc",
        agent_id=agent_id,
        namespace_id=namespace_id,
    )
    cursor = max((e["id"] for e in events), default=since_id if order != "desc" else 0)
    asyncio.create_task(_log(tenant_id, "viz_add_events", api_key_id))
    return {"events": events, "cursor": cursor}


@router.get("/pending")
async def pending_inbox_depth(
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Write-pipeline depth for the acting agent: rows queued OR mid-write.
    Counting only 'pending' reported 0 the moment a worker claimed a row —
    "all done" during the exact window callers poll for (LIT-076). Inbox
    rows are agent-scoped by design — namespace adds still enqueue under
    the agent."""
    tenant_id, _ = auth
    agent_id = require_acting_agent(agent_id)
    state = get_app_state()
    pending = await state.store.count_inflight_inbox(tenant_id, agent_id)
    return {"pending": pending}


class SearchExplainRequest(BaseModel):
    query: str
    top_k: int = Field(default=5, ge=1, le=50)
    agent_id: str | None = None
    namespace_id: str | None = None
    rehearse: bool = True
    max_candidates: int = Field(default=25, ge=1, le=EXPLAIN_CANDIDATES_MAX)
    session_id: str | None = None
    # Optional pre-decomposed query RF — skips the LLM call (what-if replays,
    # parity tests). Ignored when rehearse=True (the production facade owns
    # RF generation on that path).
    query_rf: dict | None = None


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _serialize_trace(trace: RetrievalTrace, max_candidates: int) -> dict:
    """Trace -> JSON, trimmed to the ranked head. Values are verbatim from the
    recorder; constants are echoed so the UI renders formulas without
    hardcoding them."""
    candidates = []
    for rank, (aid, score) in enumerate(trace.final[:max_candidates], start=1):
        si = trace.strength_inputs.get(aid, {})
        candidates.append(
            {
                "id": aid,
                "rank": rank,
                "domain_scores": trace.domain_scores.get(aid, {}),
                "gist_score": trace.text_scores.get(aid, 0.0),
                "w_sum": trace.w_sum.get(aid),
                "n_domains": len(trace.domain_scores.get(aid, {})),
                "breadth_bonus": trace.breadth_bonus.get(aid),
                "voted_score": trace.voted_score.get(aid),
                "strength": trace.strength.get(aid),
                "confidence_multiplier": trace.confidence_multiplier.get(aid),
                "strength_inputs": {
                    "salience": si.get("salience"),
                    "retrieval_count": si.get("retrieval_count"),
                    "created_at": _iso(si.get("created_at")),
                    "last_retrieved_at": _iso(si.get("last_retrieved_at")),
                    "replayed_at": _iso(si.get("replayed_at")),
                    "confidence": si.get("confidence"),
                },
                "pre_link_score": trace.pre_link_score.get(aid),
                "link_neighbors": trace.link_neighbors.get(aid, []),
                "link_bonus": trace.link_bonus.get(aid, 0.0),
                "topic_gist_bonus": trace.topic_gist_bonus.get(aid, 0.0),
                "final_score": score,
            }
        )
    return {
        "query_rf": trace.query_rf,
        "domain_weights": trace.domain_weights,
        "constants": {
            "gist_vote_weight": GIST_VOTE_WEIGHT,
            "topic_current_gist_bonus": TOPIC_CURRENT_GIST_BONUS,
            "breadth_alpha": ACTIVATION_COUNT_BONUS_ALPHA,
            "link_alpha": LINK_BONUS_ALPHA,
            "half_life_hours": trace.half_life_hours,
            "pool_size": ACTIVATION_POOL_SIZE,
        },
        "pool_sizes": trace.pool_sizes,
        "candidates": candidates,
    }


@router.post("/search-explain")
async def search_explain(
    body: SearchExplainRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Search with the full score breakdown (LIT-069, ADR-019).

    ``rehearse=true`` IS a production search: the same
    ``MemoryBase.retrieve_with_ids`` facade ``/memories/search`` uses — real
    rehearsal strengthening + query logging — with a ``RetrievalTrace``
    riding the same single ranking pass, so the explanation cannot drift
    from what actually happened.

    ``rehearse=false`` is the what-if mode: the side-effect-free
    ``rank_candidates`` primitive (the dream replay gate's re-entry point) —
    nothing is strengthened, nothing is logged.
    """
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    state = get_app_state()
    if body.namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, body.namespace_id, agent_id, "read"
        )
    base = state.pool.get(tenant_id, agent_id)
    trace = RetrievalTrace()

    if body.rehearse:
        raw_results = await base.retrieve_with_ids(
            body.query,
            top_k=body.top_k,
            namespace_id=body.namespace_id,
            session_id=body.session_id,
            trace=trace,
        )
    else:
        if body.query_rf is not None:
            q_rf = body.query_rf
        else:
            q_rf = (await base._generate_rf(body.query)).to_dict()
        effective_agent_id = None if body.namespace_id is not None else agent_id
        ranked = await rank_candidates(
            state.store,
            tenant_id,
            q_rf,
            base.embedder,
            top_k=body.top_k,
            agent_id=effective_agent_id,
            namespace_id=body.namespace_id,
            query_text=body.query,
            trace=trace,
            apply_topic_gist_bonus=True,
        )
        winning_ids = [aid for aid, _ in ranked]
        subgraphs = (
            await state.store.get_action_subgraphs(tenant_id, winning_ids)
            if winning_ids
            else []
        )
        by_id = {sg["id"]: sg for sg in subgraphs}
        raw_results = [
            {
                "id": aid,
                "text": by_id.get(aid, {}).get("action_text", ""),
                "source_agent_id": by_id.get(aid, {}).get("agent_id"),
            }
            for aid in winning_ids
        ]

    score_by_id = dict(trace.final)
    results = [
        {
            "id": r["id"],
            "text": r["text"],
            "source_agent_id": r.get("source_agent_id"),
            "rank": i + 1,
            "final_score": score_by_id.get(r["id"]),
        }
        for i, r in enumerate(raw_results)
    ]

    payload = _serialize_trace(trace, body.max_candidates)
    payload["rehearsed"] = body.rehearse
    asyncio.create_task(_log(tenant_id, "viz_search_explain", api_key_id))
    return {"results": results, "trace": payload}
