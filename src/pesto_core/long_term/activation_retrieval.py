"""Retrieval by domain-level activation and competitive voting (store path)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..embed import Embedder
from ..reference_frame.schemas import DOMAINS
from ._utils import apply_valence_weight_cap
from ._utils import mean_vector as _mean_vector
from ._utils import query_domain_weights as _query_domain_weights
from .salience import confidence_multiplier, memory_strength, resolve_confidence

if TYPE_CHECKING:
    from .store import MemoryStore

# Activation-count bonus: actions activated by more domains
# rank slightly higher (tie-breaker).
# Raw weighted similarity should dominate;
# bonus = 1.0 + (activation_count - 1)
#       * ACTIVATION_COUNT_BONUS_ALPHA
ACTIVATION_COUNT_BONUS_ALPHA = 0.05
# Two-hop link bonus: actions linked by shared values
# (same as in-memory graph) get a score boost from their
# linked neighbors.
LINK_BONUS_ALPHA = 0.1
# Per-domain candidate pool for activation. Closed-vocabulary domains
# (temporal_scope) tie at cosine 1.0 for large fractions of a tenant's
# memories; a small pool makes tie inclusion arbitrary and drops the
# domain's vote for memories that should have received it (found by the
# retrieval evals). 200 keeps the pool deterministic for realistic
# per-agent corpora while bounding pgvector work.
ACTIVATION_POOL_SIZE = 200

# Gist channel (ADR-013): the whole action sentence — the memory graph's root
# node — casts a vote alongside the five frame domains. The cap keeps
# structure dominant: frame weights normalize to 1.0 and the gist vote adds
# at most GIST_VOTE_WEIGHT, so structural matches always outvote a pure text
# echo. The gist vote does NOT count toward the multi-domain breadth bonus.
# Q4 (a structure-only win: RAG scores 0.00 on it) is the permanent
# regression gate for this constant — if raising it ever degrades a
# structural win, the change is wrong by definition.
GIST_VOTE_WEIGHT = 0.3
# Current topic page (topics.current_gist_id) in a namespace search. Added
# after the link bonus, and only on the user-facing ranking path — the dream
# replay gate does not apply it. 0.35 sits just above the whole-text vote
# cap, so a current gist the text channel already activated outranks a
# supporting memory that leads by a modest structural margin. Archived gist
# versions are not current and receive nothing. A gist with no text embedding
# never enters the pool, so the bonus cannot surface a page search cannot see.
TOPIC_CURRENT_GIST_BONUS = 0.35

# TODO v1.1: activation-count bonus tuning
# Memory consolidation (dreaming/forgetting) is specified in ADR-015 and the
# long_term.consolidation package; dormant rows are excluded upstream in
# activate_by_domain, so retrieval here already respects it.


@dataclass
class RetrievalTrace:
    """Optional recorder for one ranking pass (ADR-019, LIT-069).

    Observation only: every field is a snapshot of a value the production
    pipeline already computes. Passing a trace must never change ranking —
    parallel scoring implementations are forbidden; extend this recorder
    instead. Keys are action ids.
    """

    query_text: str | None = None
    query_rf: dict | None = None
    domain_weights: dict[str, float] | None = None
    half_life_hours: float | None = None
    pool_sizes: dict[str, int] = field(default_factory=dict)
    domain_scores: dict[int, dict[str, float]] = field(default_factory=dict)
    text_scores: dict[int, float] = field(default_factory=dict)
    w_sum: dict[int, float] = field(default_factory=dict)
    breadth_bonus: dict[int, float] = field(default_factory=dict)
    voted_score: dict[int, float] = field(default_factory=dict)
    strength: dict[int, float] = field(default_factory=dict)
    confidence_multiplier: dict[int, float] = field(default_factory=dict)
    strength_inputs: dict[int, dict] = field(default_factory=dict)
    pre_link_score: dict[int, float] = field(default_factory=dict)
    link_neighbors: dict[int, list[int]] = field(default_factory=dict)
    link_bonus: dict[int, float] = field(default_factory=dict)
    topic_gist_bonus: dict[int, float] = field(default_factory=dict)
    final: list[tuple[int, float]] = field(default_factory=list)


async def _rank_candidates(
    store: "MemoryStore",
    tenant_id: str,
    query_reference_frame: dict,
    embedder: Embedder,
    top_k: int,
    *,
    agent_id: str | None,
    namespace_id: str | None = None,
    domain_weights: dict[str, float] | None,
    half_life_hours: float | None = 168.0,
    query_text: str | None = None,
    exclude_action_ids: set[int] | None = None,
    trace: RetrievalTrace | None = None,
    apply_topic_gist_bonus: bool = False,
    include_archived: bool = False,
) -> list[tuple[int, float]]:
    """Steps 1–4b: embed query RF, activate, vote, apply salience + link spreading.

    When query_text is provided, the whole-sentence gist channel also votes
    (capped by GIST_VOTE_WEIGHT); with query_text=None the ranking is
    identical to the frames-only pipeline.

    exclude_action_ids ranks against the store as it will be once those
    memories are archived (LIT-049): they occupy no candidate-pool slots and
    are dropped from link-bonus neighbor sets — the same treatment the SQL
    gives dormant rows. The ranking rules themselves are untouched.

    Returns the top-k winning (action_id, final_score) pairs in ranked order.
    """
    if agent_id is not None and namespace_id is not None:
        raise ValueError("agent_id and namespace_id are mutually exclusive")
    if domain_weights is None:
        # Valence stays searchable. On a mixed query it is only a small vote.
        # See apply_valence_weight_cap. Caller-supplied weights are used as given.
        weights = apply_valence_weight_cap(_query_domain_weights(query_reference_frame))
    else:
        weights = domain_weights
    exclude = exclude_action_ids or set()
    if trace is not None:
        trace.query_text = query_text
        trace.query_rf = query_reference_frame
        trace.domain_weights = dict(weights)
        trace.half_life_hours = half_life_hours

    # 1. Collect texts per domain from the query reference frame
    domain_texts: dict[str, list[str]] = {}
    for domain in DOMAINS:
        values = query_reference_frame.get(domain) or []
        if not isinstance(values, list):
            values = [values]
        texts = [str(x).strip() for x in values if x is not None and str(x).strip()]
        if texts:
            domain_texts[domain] = texts

    # 2. Embed query RF per domain — mean vector when a domain has multiple values.
    #    All domains run concurrently; the query goes through the same embedding
    #    pipeline as stored memories so similarity is an apples-to-apples comparison.
    query_embeddings: dict[str, list[float]] = {}
    if domain_texts:
        domains_list = list(domain_texts.keys())
        embed_results = await asyncio.gather(
            *[embedder.embed_batch(domain_texts[d]) for d in domains_list]
        )
        for domain, vecs in zip(domains_list, embed_results):
            mean_vec = _mean_vector(vecs)
            if mean_vec is not None:
                query_embeddings[domain] = mean_vec

    # 2b. Gist channel: embed the whole query sentence (ADR-013). Goes through
    #     the same embedder as everything else; stored memories were embedded
    #     once at encode time.
    query_text_vec: list[float] | None = None
    if query_text is not None and query_text.strip():
        query_text_vec = (await embedder.embed_batch([query_text.strip()]))[0]

    # 3. Domain activation over ALL actions for tenant/agent — no field
    #    pre-filter. Every memory competes; field bias emerges from voting
    #    weights, not hard exclusion. All domains (and the gist channel when
    #    active) run concurrently.
    domain_results: dict[str, list[tuple[int, float]]] = {}
    text_scores: dict[int, float] = {}
    activation_tasks = []
    domains_qvec = list(query_embeddings.items())
    # Excluded ids must not occupy pool slots: over-fetching by len(exclude)
    # and dropping them yields exactly the top-ACTIVATION_POOL_SIZE of a store
    # without those rows, because per-row similarity scores are independent.
    pool_size = ACTIVATION_POOL_SIZE + len(exclude)
    archive_kw = {"include_archived": True} if include_archived else {}
    for domain, qvec in domains_qvec:
        activation_tasks.append(
            store.activate_by_domain(
                tenant_id,
                domain,
                qvec,
                top_k=pool_size,
                agent_id=agent_id,
                namespace_id=namespace_id,
                candidate_action_ids=None,
                **archive_kw,
            )
        )
    if query_text_vec is not None:
        activation_tasks.append(
            store.activate_by_text(
                tenant_id,
                query_text_vec,
                top_k=pool_size,
                agent_id=agent_id,
                namespace_id=namespace_id,
                **archive_kw,
            )
        )
    if activation_tasks:
        activation_results = await asyncio.gather(*activation_tasks)
        if exclude:
            activation_results = [
                [(aid, s) for aid, s in result if aid not in exclude][
                    :ACTIVATION_POOL_SIZE
                ]
                for result in activation_results
            ]
        domain_results = {
            domain: result
            for (domain, _), result in zip(domains_qvec, activation_results)
        }
        if query_text_vec is not None:
            text_scores = dict(activation_results[-1])
    if trace is not None:
        trace.pool_sizes = {d: len(r) for d, r in domain_results.items()}
        if query_text_vec is not None:
            trace.pool_sizes["text"] = len(text_scores)
        trace.text_scores = dict(text_scores)

    # 4. Competitive voting: each domain casts a weighted vote for each action it
    #    activated. Actions activated by more domains receive a small bonus —
    #    breadth of match (goals + entities + temporal) beats depth in one domain.
    action_scores: dict[int, dict[str, float]] = {}
    for domain, pairs in domain_results.items():
        for action_id, score in pairs:
            if action_id not in action_scores:
                action_scores[action_id] = {}
            action_scores[action_id][domain] = score
    combined: list[tuple[float, int]] = []
    for action_id in set(action_scores) | set(text_scores):
        scores_by_domain = action_scores.get(action_id, {})
        w_sum = 0.0
        for domain in DOMAINS:
            if domain in scores_by_domain:
                w_sum += weights.get(domain, 0.0) * scores_by_domain[domain]
        # gist vote: capped, and excluded from the breadth bonus below —
        # a pure text echo must not masquerade as structural breadth
        w_sum += GIST_VOTE_WEIGHT * text_scores.get(action_id, 0.0)
        n_activated = len(scores_by_domain)
        # bonus rewards multi-domain match; single-domain (or gist-only)
        # activations get no bonus
        bonus = 1.0 + max(n_activated - 1, 0) * ACTIVATION_COUNT_BONUS_ALPHA
        combined.append((w_sum * bonus, action_id))
        if trace is not None:
            trace.domain_scores[action_id] = dict(scores_by_domain)
            trace.w_sum[action_id] = w_sum
            trace.breadth_bonus[action_id] = bonus
            trace.voted_score[action_id] = w_sum * bonus
    combined.sort(key=lambda x: (-x[0], x[1]))
    score_by_action = {aid: score for score, aid in combined}

    # 4a. Salience + rehearsal + confidence multiplier: intrinsic importance,
    #     retrieval history, and epistemic confidence (ADR-017) scale each
    #     action's own score before spreading activation amplifies it via
    #     link bonus. Confidence is a read-time modifier applied ON TOP of
    #     memory_strength, never inside it (ADR-017 as amended, PR #73
    #     review): caller-asserted trust sways surfacing only — the dormancy
    #     sweep ranks by the usage-only strength scalar.
    #     NOTE: ordering is intentional — salience is applied BEFORE link
    #     spreading so that high-salience memories propagate a larger bonus
    #     to their neighbors (important memories pull related ones up).
    all_candidate_ids = list(score_by_action.keys())
    if all_candidate_ids:
        meta = await store.get_action_metadata(tenant_id, all_candidate_ids)
        for aid in score_by_action:
            raw = meta.get(aid, (0.5, 0, None, None, None, None))
            (
                sal,
                ret_count,
                created_at,
                last_retrieved_at,
                replayed_at,
                confidence,
            ) = raw[:6]
            # Trailing flag added with pinning. Older fakes return six fields;
            # those rows are not pinned.
            pinned = bool(raw[6]) if len(raw) > 6 else False
            strength = memory_strength(
                sal,
                ret_count,
                created_at,
                last_retrieved_at,
                replayed_at=replayed_at,
                half_life_hours=half_life_hours,
                pinned=pinned,
            )
            conf_mult = confidence_multiplier(confidence)
            score_by_action[aid] *= strength * conf_mult
            if trace is not None:
                trace.strength[aid] = strength
                trace.confidence_multiplier[aid] = conf_mult
                trace.strength_inputs[aid] = {
                    "salience": sal,
                    "retrieval_count": ret_count,
                    "created_at": created_at,
                    "last_retrieved_at": last_retrieved_at,
                    "replayed_at": replayed_at,
                    "confidence": confidence,
                }
        combined = [(score_by_action[aid], aid) for _, aid in combined]
        combined.sort(key=lambda x: (-x[0], x[1]))

    # 4b. Two-hop link bonus: memories sharing values with high-scoring
    #     memories get a boost — spreading activation (associative recall).
    #     Snapshot scores before spreading so the bonus doesn't cascade
    #     through in-place mutation (which inflates scores when many
    #     memories share common values like temporal_scope).
    #     The bonus uses the MEAN neighbor score, not the sum: summing made
    #     the boost scale with cluster size, letting large exact-string
    #     clusters intrude on unrelated queries (found by the retrieval
    #     evals). Mean keeps the bonus bounded by LINK_BONUS_ALPHA.
    all_action_ids = list(score_by_action.keys())
    if all_action_ids:
        linked = await store.get_linked_action_ids(
            tenant_id, all_action_ids, agent_id=agent_id, namespace_id=namespace_id
        )
        pre_link = dict(score_by_action)
        for action_id in score_by_action:
            # Excluded neighbors leave the mean entirely (numerator and
            # denominator) — get_linked_action_ids drops dormant endpoints,
            # it does not zero-score them, so the simulation must match.
            neighbors = [
                linked_id
                for linked_id in linked.get(action_id, [])
                if linked_id not in exclude
            ]
            neighbor_scores = [pre_link.get(linked_id, 0.0) for linked_id in neighbors]
            neighbor_mean = (
                sum(neighbor_scores) / len(neighbor_scores) if neighbor_scores else 0.0
            )
            score_by_action[action_id] = pre_link[action_id] + (
                LINK_BONUS_ALPHA * neighbor_mean
            )
            if trace is not None:
                trace.pre_link_score[action_id] = pre_link[action_id]
                trace.link_neighbors[action_id] = neighbors
                trace.link_bonus[action_id] = LINK_BONUS_ALPHA * neighbor_mean
        combined = [(score_by_action[aid], aid) for score, aid in combined]
        combined.sort(key=lambda x: (-x[0], x[1]))

    # 4c. Current topic gist bonus. Namespace searches only, and only when
    # the caller asked (user-facing retrieve and search-explain). The replay
    # gate leaves this off so consolidation ranking stays unchanged.
    if (
        apply_topic_gist_bonus
        and namespace_id is not None
        and score_by_action
        and getattr(type(store), "list_current_gist_ids", None) is not None
    ):
        current_gists = await store.list_current_gist_ids(tenant_id, namespace_id)
        boosted = False
        for action_id in score_by_action:
            if action_id in current_gists:
                score_by_action[action_id] += TOPIC_CURRENT_GIST_BONUS
                boosted = True
                if trace is not None:
                    trace.topic_gist_bonus[action_id] = TOPIC_CURRENT_GIST_BONUS
        if boosted:
            combined = [(score_by_action[aid], aid) for aid in score_by_action]
            combined.sort(key=lambda x: (-x[0], x[1]))

    if trace is not None:
        trace.final = [(aid, score) for score, aid in combined]
    return [(aid, score) for score, aid in combined[:top_k]]


# User-facing search looks past the first k neighbors so a later eligible
# hit can replace a nearer neighbor that does not answer the question.
_ELIGIBLE_POOL = 25


async def _eligible_ranking(
    store: "MemoryStore",
    tenant_id: str,
    ranked: list[tuple[int, float]],
    *,
    query_text: str | None,
    query_rf: dict,
    text_scores: dict[int, float],
    domain_scores: dict[int, dict[str, float]],
    top_k: int,
    trace: RetrievalTrace | None,
) -> list[tuple[int, float]]:
    """Drop ranked neighbors that do not answer the question.

    Dream replay calls ``rank_candidates`` directly and does not use this
    gate. User-facing retrieve does, so an unsupported nearest neighbor
    cannot fill an empty answer.
    """
    from .relevance import hit_is_supported

    if not ranked:
        return []
    if not query_text:
        kept = ranked[:top_k]
        if trace is not None:
            trace.final = list(kept)
        return kept
    ids = [aid for aid, _ in ranked]
    subgraphs = await store.get_action_subgraphs(tenant_id, ids)
    by_id = {sg["id"]: sg for sg in subgraphs if "id" in sg}
    if not by_id:
        # Older test doubles return subgraphs in request order without ids.
        by_id = {
            action_id: sg
            for action_id, sg in zip(ids, subgraphs)
            if isinstance(sg, dict)
        }
    kept: list[tuple[int, float]] = []
    for action_id, score in ranked:
        sg = by_id.get(action_id) or {}
        text = str(sg.get("action_text") or "")
        if hit_is_supported(
            query_text=query_text,
            memory_text=text,
            text_score=text_scores.get(action_id),
            domain_scores=domain_scores.get(action_id),
            provenance=sg.get("provenance"),
        ):
            kept.append((action_id, score))
        if len(kept) >= top_k:
            break
    if trace is not None:
        trace.final = list(kept)
    return kept


async def rank_candidates(
    store: "MemoryStore",
    tenant_id: str,
    query_reference_frame: dict,
    embedder: Embedder,
    top_k: int = 1,
    *,
    agent_id: str | None = None,
    namespace_id: str | None = None,
    domain_weights: dict[str, float] | None = None,
    half_life_hours: float | None = 168.0,
    query_text: str | None = None,
    exclude_action_ids: set[int] | None = None,
    trace: RetrievalTrace | None = None,
    apply_topic_gist_bonus: bool = False,
    include_archived: bool = False,
) -> list[tuple[int, float]]:
    """Side-effect-free ranking: the full activation pipeline returning ranked
    (action_id, final_score) pairs WITHOUT recording rehearsal or logging the
    query.

    This is the replay-validation primitive for consolidation (ADR-015 Phase 2):
    a dream pass must be able to re-run historical queries against the store
    without its own traffic counting as retrieval (which would refresh the very
    memories it is about to demote — a self-licking loop). Pass query_text
    so the whole-text gist channel (ADR-013) votes here exactly as it does for
    users. ``apply_topic_gist_bonus`` defaults off: the replay gate must not
    change when a namespace has a current topic gist. User-facing retrieve
    and search-explain turn it on.

    exclude_action_ids ranks against the post-archive world (LIT-049): the
    replay gate passes its cluster's source ids so the gist earns its rank
    without pool slots or link bonus from the memories whose archival it is
    trying to justify. Excluded ids never appear in the result.
    """
    return await _rank_candidates(
        store,
        tenant_id,
        query_reference_frame,
        embedder,
        top_k,
        agent_id=agent_id,
        namespace_id=namespace_id,
        domain_weights=domain_weights,
        half_life_hours=half_life_hours,
        query_text=query_text,
        exclude_action_ids=exclude_action_ids,
        trace=trace,
        apply_topic_gist_bonus=apply_topic_gist_bonus,
        include_archived=include_archived,
    )


async def _fetch_and_record(
    store: "MemoryStore",
    tenant_id: str,
    winning_ids: list[int],
) -> list[dict]:
    """Fetch subgraphs for winning IDs and record retrievals (rehearsal)."""
    subgraphs = await store.get_action_subgraphs(tenant_id, winning_ids)
    await store.record_retrievals(tenant_id, winning_ids)
    return subgraphs


async def _log_query(
    store: "MemoryStore",
    tenant_id: str,
    *,
    agent_id: str | None,
    namespace_id: str | None,
    query_text: str | None,
    query_rf: dict,
    results: list[tuple[int, float]],
    top_k: int,
    session_id: str | None = None,
) -> None:
    """Persist the query and its ranked results for retrieval observability.

    No-op for internal callers that do not supply query_text/agent_id (e.g.
    tests and non-user-facing retrieval). Empty queries are still logged.
    """
    if query_text is None or agent_id is None:
        return
    await store.log_query(
        tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        query_text=query_text,
        query_rf=query_rf,
        results=results,
        top_k=top_k,
        session_id=session_id,
    )


async def retrieve_by_activation(
    store: "MemoryStore",
    tenant_id: str,
    query_reference_frame: dict,
    embedder: Embedder,
    top_k: int = 1,
    *,
    agent_id: str | None = None,
    namespace_id: str | None = None,
    domain_weights: dict[str, float] | None = None,
    half_life_hours: float | None = 168.0,
    query_text: str | None = None,
    query_agent_id: str | None = None,
    query_session_id: str | None = None,
) -> list[str]:
    """Retrieve top-k action texts by domain activation and competitive voting.
    All actions for the tenant (and optional agent/namespace) are considered.
    Pass namespace_id to query across a shared namespace (all agents' memories).
    Pass agent_id to query only that agent's private memories.
    The two are mutually exclusive — passing both raises ValueError.
    Pass half_life_hours=None to disable temporal decay.
    Pass query_text + query_agent_id to record the query for observability.
    """
    from .relevance import query_seeks_past

    pool = max(top_k, _ELIGIBLE_POOL) if query_text else top_k
    trace = RetrievalTrace() if query_text else None
    ranked = await _rank_candidates(
        store,
        tenant_id,
        query_reference_frame,
        embedder,
        pool,
        agent_id=agent_id,
        namespace_id=namespace_id,
        domain_weights=domain_weights,
        half_life_hours=half_life_hours,
        query_text=query_text,
        trace=trace,
        apply_topic_gist_bonus=True,
        include_archived=query_seeks_past(query_text, query_reference_frame),
    )
    ranked = await _eligible_ranking(
        store,
        tenant_id,
        ranked,
        query_text=query_text,
        query_rf=query_reference_frame,
        text_scores=dict(trace.text_scores) if trace is not None else {},
        domain_scores=dict(trace.domain_scores) if trace is not None else {},
        top_k=top_k,
        trace=trace,
    )
    winning_ids = [aid for aid, _ in ranked]

    # 5+6. Fetch subgraphs and record rehearsal
    subgraphs = (
        await _fetch_and_record(store, tenant_id, winning_ids) if winning_ids else []
    )
    await _log_query(
        store,
        tenant_id,
        agent_id=query_agent_id,
        namespace_id=namespace_id,
        query_text=query_text,
        query_rf=query_reference_frame,
        results=ranked,
        top_k=top_k,
        session_id=query_session_id,
    )
    return [sg["action_text"] for sg in subgraphs if "action_text" in sg]


async def retrieve_by_activation_with_ids(
    store: "MemoryStore",
    tenant_id: str,
    query_reference_frame: dict,
    embedder: Embedder,
    top_k: int = 1,
    *,
    agent_id: str | None = None,
    namespace_id: str | None = None,
    domain_weights: dict[str, float] | None = None,
    half_life_hours: float | None = 168.0,
    query_text: str | None = None,
    query_agent_id: str | None = None,
    query_session_id: str | None = None,
    trace: RetrievalTrace | None = None,
) -> list[dict]:
    """Same retrieval pipeline as retrieve_by_activation, but returns
    [{"id": int, "text": str}, ...] instead of plain strings.

    Used by the user-facing REST API so callers can reference memories by ID
    for deletion. Rehearsal strengthening is applied identically to the text path.
    Pass namespace_id to query across a shared namespace; mutually exclusive
    with agent_id.
    Pass half_life_hours=None to disable temporal decay.
    Pass query_text + query_agent_id to record the query for observability.
    """
    from .relevance import query_seeks_past

    pool = max(top_k, _ELIGIBLE_POOL) if query_text else top_k
    ranking_trace = (
        trace if trace is not None else (RetrievalTrace() if query_text else None)
    )
    ranked = await _rank_candidates(
        store,
        tenant_id,
        query_reference_frame,
        embedder,
        pool,
        agent_id=agent_id,
        namespace_id=namespace_id,
        domain_weights=domain_weights,
        half_life_hours=half_life_hours,
        query_text=query_text,
        trace=ranking_trace,
        apply_topic_gist_bonus=True,
        include_archived=query_seeks_past(query_text, query_reference_frame),
    )
    ranked = await _eligible_ranking(
        store,
        tenant_id,
        ranked,
        query_text=query_text,
        query_rf=query_reference_frame,
        text_scores=dict(ranking_trace.text_scores)
        if ranking_trace is not None
        else {},
        domain_scores=(
            dict(ranking_trace.domain_scores) if ranking_trace is not None else {}
        ),
        top_k=top_k,
        trace=trace if trace is not None else ranking_trace,
    )
    winning_ids = [aid for aid, _ in ranked]

    subgraphs = (
        await _fetch_and_record(store, tenant_id, winning_ids) if winning_ids else []
    )
    await _log_query(
        store,
        tenant_id,
        agent_id=query_agent_id,
        namespace_id=namespace_id,
        query_text=query_text,
        query_rf=query_reference_frame,
        results=ranked,
        top_k=top_k,
        session_id=query_session_id,
    )
    # source_agent_id = the authoring agent (provenance; namespace results
    # span agents). Epistemic provenance fields (ADR-017) ride the same way —
    # already selected by get_action_subgraphs, no extra SQL. confidence is
    # the RESOLVED effective value (what scoring used); the raw fields come
    # along so callers can do their own trust reasoning.
    results = []
    for sg in subgraphs:
        if "action_text" not in sg:
            continue
        prov = sg.get("provenance") or {}
        results.append(
            {
                "id": sg["id"],
                "text": sg["action_text"],
                "source_agent_id": sg.get("agent_id"),
                "source_type": prov.get("source_type"),
                "confidence": resolve_confidence(prov),
                "evidence_count": prov.get("evidence_count"),
                "verified": prov.get("verified"),
            }
        )
    return results
