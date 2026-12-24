"""Storage protocols: memory persistence, namespace ACLs, and platform concerns.

Split so an alternative backend can implement only what it needs:

- ``MemoryStorage``    — memory rows, domain activation, links, metadata
- ``NamespaceStorage`` — namespaces, grants, access checks
- ``PlatformStorage``  — API keys, usage logs, query logs / traces

``MemoryStore`` composes all three; it is the full contract implemented by
``PostgresMemoryStore`` and the type used where the whole surface is needed.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ..memory_base.schemas import Memory

# Precomputed embeddings: dict mapping domain -> list of (value_str, embedding_list).
# Encoder produces these when building the graph; store must NOT re-embed.
ValueEmbeddingsByDomain = dict[str, list[tuple[str, list[float]]]]


@runtime_checkable
class MemoryStorage(Protocol):
    """Memory persistence and domain activation: add memory, activate,
    filter by field, get subgraphs.

    Note: @runtime_checkable only verifies method names, not that they
    are async. A sync implementation will pass isinstance() checks but
    fail at await time. All methods must be async def.
    """

    async def add_memory(
        self,
        tenant_id: str,
        agent_id: str,
        memory: "Memory",
        value_embeddings_by_domain: ValueEmbeddingsByDomain,
        *,
        salience: float = 0.5,
        namespace_id: str | None = None,
        text_embedding: list[float] | None = None,
        topic_id: int | None = None,
    ) -> dict:
        """Persist one memory: insert action row + domain value
        rows. Uses precomputed embeddings only; do not re-embed.
        When namespace_id is set the memory is namespace-scoped;
        agent_id is recorded as provenance only.
        ``memory.provenance`` (ADR-017), when set, is persisted
        verbatim on the action row.
        ``topic_id``, when set, attaches the new action to that topic in
        the same transaction.
        Returns audit info for the add_events trail (LIT-039):
        {action_id, links_created, linked_action_ids}.
        """

    async def delete_memory(
        self, tenant_id: str, action_id: int, *, agent_id: str | None = None
    ) -> bool:
        """Soft-delete a memory by setting ``deleted_at``. The row stays.

        Returns True when the row was newly soft-deleted. Returns False when
        the row is missing, already deleted, protected, a gist version, another
        tenant, or ``agent_id`` is set and the row belongs to a different
        agent. A miss and an agent mismatch are the same result. Hard delete
        is ``purge_memory``.
        """

    async def delete_memory_if_underived(self, tenant_id: str, action_id: int) -> bool:
        """Delete an action only if NO memory_derivations row names it as the
        derived memory — the atomic fence for orphan-gist cleanup (ADR-015).

        The provenance check and the delete must be one statement: a demotion
        that commits between a caller's provenance snapshot and its delete
        turns the gist into a covering memory, and deleting it would CASCADE
        its provenance rows away, stranding archived sources with no cover.

        Returns True if a row was deleted, False if not found, other tenant,
        or fenced off by existing provenance.
        """

    async def delete_all_memories(
        self, tenant_id: str, *, agent_id: str | None = None
    ) -> int:
        """Delete all actions for this tenant (and optional agent).

        Domain rows are removed by CASCADE.
        Returns the number of actions deleted.
        """

    async def activate_by_domain(
        self,
        tenant_id: str,
        domain: str,
        query_embedding: list[float],
        top_k: int = 50,
        *,
        agent_id: str | None = None,
        candidate_action_ids: list[int] | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, float]]:
        """Vector similarity in DB for one domain.

        Returns (action_id, score) with at most one row per
        action_id. When an action has multiple values in that
        domain (e.g. 3 goals), aggregate: take MAX similarity
        across its values so each action appears once with a
        single score. When candidate_action_ids is provided
        (e.g. from filter_by_field), the SQL MUST restrict to
        those actions (WHERE action_id IN (...)) so Postgres
        does not score actions that will be discarded.
        """

    async def get_nearest_domain_value(
        self,
        tenant_id: str,
        domain: str,
        query_embedding: list[float],
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> tuple[str, float] | None:
        """Nearest stored value string in this domain and scope (LIT-043
        value resolution). Returns (value, cosine_similarity) or None when
        the scope has no rows."""

    async def activate_by_text(
        self,
        tenant_id: str,
        query_embedding: list[float],
        top_k: int = 50,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, float]]:
        """Whole-sentence gist similarity (ADR-013): cosine between the query
        text embedding and actions.text_embedding. Returns (action_id, score);
        rows with NULL text_embedding are skipped. ``include_archived`` is
        the past-question path: a superseded value can still answer what
        used to be true."""

    async def filter_by_field(
        self,
        tenant_id: str,
        field: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[int]:
        """Action IDs with exact field match."""

    async def list_action_ids(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[int]:
        """All action IDs for the tenant (for building a full graph for viewing)."""

    async def get_action_subgraphs(
        self, tenant_id: str, action_ids: list[int]
    ) -> list[dict]:
        """Full data for given action IDs: action_text, field,
        and per-domain values (and embeddings if needed for
        refinement).
        """

    async def get_linked_action_ids(
        self,
        tenant_id: str,
        action_ids: list[int],
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> dict[int, list[int]]:
        """Two-hop links: for each action_id, return list of
        linked action_ids (shared values, same tenant/agent or namespace).
        Pass namespace_id to find links across all agents in that namespace.
        Used to boost retrieval for related actions."""

    async def get_action_metadata(
        self, tenant_id: str, action_ids: list[int]
    ) -> dict[
        int,
        tuple[
            float,
            int,
            datetime | None,
            datetime | None,
            datetime | None,
            float | None,
            bool,
        ],
    ]:
        """Return {action_id: (salience, retrieval_count, created_at,
        last_retrieved_at, replayed_at, confidence, pinned)} for scoring.
        last_retrieved_at drives rehearsal-aware decay (ADR-015 Phase 1);
        replayed_at is the bounded dream-replay refresh (Phase 2 step 5, read
        at REPLAY_WEIGHT); confidence is the RESOLVED effective confidence
        from the row's provenance (ADR-017) — None when no claim was made.
        ``pinned`` is true when the row's own pin is set or it is the current
        gist of a pinned topic; scoring then skips temporal decay."""

    async def record_retrievals(self, tenant_id: str, action_ids: list[int]) -> None:
        """Increment retrieval_count and set last_retrieved_at for
        retrieved actions (rehearsal strengthening)."""

    # --- Consolidation / forgetting (ADR-015) ---

    async def get_consolidation_candidates(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        limit: int = 500,
    ) -> list[
        tuple[
            int,
            float,
            int,
            "datetime | None",
            "datetime | None",
            "datetime | None",
            bool,
        ]
    ]:
        """Live actions' scoring metadata (id, salience, retrieval_count,
        created_at, last_retrieved_at, replayed_at, is_derived),
        oldest-untouched first, for a dream pass. Caller applies
        memory_strength() + the dormancy threshold. is_derived is True when
        the row's provenance claims source_type="derived" (a consolidation
        gist) — the gist retention class (ADR-020) scores those on a longer
        half-life / post-birth immunity. Deliberately no confidence element
        (ADR-017 as amended, PR #73 review): the sweep ranks by usage-only
        strength — caller-asserted trust affects surfacing at retrieval,
        never durability."""

    async def get_queries_for_actions(
        self, tenant_id: str, action_ids: list[int], *, limit: int = 50
    ) -> list[dict]:
        """Historical queries that retrieved any of these memories, for the
        replay-validation gate. Returns [{"query_text", "query_rf"}]."""

    async def archive_actions(self, tenant_id: str, action_ids: list[int]) -> int:
        """Soft-archive (demote) memories — set archived_at. Idempotent, never
        deletes. Returns the count newly archived. Implementations record an
        archive receipt when they accept an actor and a reason."""

    async def add_derivations(
        self,
        tenant_id: str,
        derived_id: int,
        source_ids: list[int],
        *,
        kind: str = "consolidation",
        run_id: str | None = None,
    ) -> int:
        """Record provenance edges (derived_id ← source_ids). Idempotent on the
        (derived_id, source_id) pair. Returns edges inserted.
        ``run_id`` traces the derivation to the dream pass that produced it
        (ADR-015 #adr-review, 2026-07-07) — audit trail, not a dedup guarantee
        (dedup already comes from the unique pair + archived_at exclusion)."""

    async def add_link(
        self, tenant_id: str, action_id_1: int, action_id_2: int
    ) -> bool:
        """Insert one two-hop association edge (REM link discovery). Both
        endpoints must be this tenant's. Idempotent. Returns True if inserted."""

    async def demote_cluster(
        self,
        tenant_id: str,
        gist_id: int,
        source_ids: list[int],
        *,
        run_id: str | None = None,
        inherit_to: list[int] | None = None,
        kind: str = "consolidation",
        not_retrieved_since: "datetime | None" = None,
    ) -> tuple[int, int]:
        """Atomically demote a gate-validated cluster behind its gist: archive
        the sources, write provenance edges (gist ← sources, tagged run_id),
        and link the gist to ``inherit_to`` (the sources' external neighbors)
        in ONE transaction. The governing invariant — nothing is demoted
        without a covering gist — is enforced by the database, not call order:
        a crash can never leave sources archived without provenance or with
        half-inherited links. All-or-nothing rehearsal guard: when
        ``not_retrieved_since`` is given and ANY source was retrieved after
        it, nothing is demoted. Returns (sources_archived, links_inherited);
        (0, 0) — with no provenance or links written — when the demotion was
        aborted or raced, in which case the caller must delete the gist."""

    async def record_replays(self, tenant_id: str, action_ids: list[int]) -> None:
        """Dream-replay strengthening (ADR-015 Phase 2 step 5): set replayed_at
        for memories the replay gate saw still ranking well. Never touches
        retrieval_count or last_retrieved_at — dream traffic must not count
        as real rehearsal (it is read at REPLAY_WEIGHT, salience.py)."""

    # --- Dream-run lifecycle (ADR-016 scheduled sweep) ---

    async def start_dream_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        lease_hours: float = 2.0,
    ) -> bool:
        """Open a dream_runs row (status='running') for this pass — or refuse.

        'running' is an exclusive per-scope lease (DB-enforced, partial unique
        index): returns False when another live pass holds this tenant×scope,
        so two passes can never double-gist the same clusters. Stale holders
        (older than ``lease_hours``) are expired to 'failed' first; the
        janitor collects their pending gists."""

    async def get_active_dream_run_id(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> str | None:
        """Find the active lease for a tenant and exact dream scope."""
        ...

    async def record_pending_gist(
        self, tenant_id: str, run_id: str, gist_id: int
    ) -> None:
        """Append a just-persisted gist id to the run's pending list, BEFORE
        its provenance exists — so a crash mid-gate leaves the gist
        discoverable by the janitor instead of orphaned."""

    async def finish_dream_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        status: str,
        report: dict | None = None,
    ) -> None:
        """Close a dream_runs row: status ('completed' | 'failed'),
        finished_at=now, and the pass report (None for failures)."""

    async def get_dream_run(self, tenant_id: str, run_id: str) -> dict | None:
        """Return a tenant-scoped dream run and its persisted report."""
        ...

    async def list_dream_runs(
        self,
        tenant_id: str,
        *,
        namespace_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """Newest stored dream runs. A namespace keeps that space. With no
        namespace, an agent id keeps that agent's private runs."""
        ...

    async def delete_private_memories(self, tenant_id: str, agent_id: str) -> int:
        """Delete memories with no namespace. Memories in a space stay."""
        ...

    async def find_stale_dream_runs(
        self, tenant_id: str, *, older_than_hours: float = 2.0
    ) -> list[dict]:
        """Dead runs whose pending gists may need cleanup: 'running' past the
        lease (hard kills) plus 'failed' with a non-empty pending list (their
        own failure-path cleanup didn't finish). Returns
        [{"run_id", "pending_gist_ids", "status"}] for the janitor."""

    async def clear_pending_gists(self, tenant_id: str, run_id: str) -> None:
        """Empty a run's pending_gist_ids once every id has been resolved
        (deleted as an orphan, or confirmed committed) — cleaned runs must
        not be rescanned on every sweep."""

    async def get_run_derived_ids(self, tenant_id: str, run_id: str) -> set[int]:
        """Distinct derived_ids in memory_derivations for this run — the gists
        whose demotion actually committed (janitor: pending minus these =
        orphans)."""

    async def list_agents(self, tenant_id: str) -> list[str]:
        """Return distinct agent_ids that have memories for this tenant,
        sorted. The ``__dream__`` sentinel (namespace-gist author) is excluded
        — it is not a real agent space."""

    async def list_tenants(self) -> list[str]:
        """Distinct tenant_ids with live memories OR unresolved dream runs,
        sorted. Powers the dream sweep's tenant iteration — necessarily
        unscoped (it enumerates the tenants themselves); every downstream call
        re-applies tenant_id. Fully-archived/emptied tenants with leftover
        runs stay visible so the janitor still visits them."""

    async def list_recent_actions(
        self,
        tenant_id: str,
        top_k: int = 10,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, str, "datetime | None"]]:
        """Return (id, action_text, created_at) by recency desc, up to top_k
        rows. Dormant (archived) memories are excluded unless
        ``include_archived`` — the explicit audit/restore path (ADR-015)."""


@runtime_checkable
class NamespaceStorage(Protocol):
    """Shared namespaces: lifecycle, agent grants, and access checks."""

    async def create_namespace(
        self,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
    ) -> dict:
        """Create a shared namespace under the tenant.

        Returns a dict with namespace_id, name, read_policy, write_policy, created_at.
        Raises on duplicate (tenant_id, name).
        """

    async def create_namespace_with_agents(
        self,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
        agents: list[str],
    ) -> dict:
        """Create a namespace and grant the given agents in a single transaction.

        Each agent is granted can_read=True, can_write=True. Returns the same shape
        as create_namespace plus agents: [{agent_id, can_read, can_write}].
        Raises on duplicate (tenant_id, name); rolls back grants on any failure.
        """

    async def grant_agent(
        self,
        namespace_id: str,
        agent_id: str,
        can_read: bool,
        can_write: bool,
    ) -> dict:
        """Grant an agent access to a namespace.

        Returns a dict with namespace_id, agent_id, can_read, can_write.
        Upserts on (namespace_id, agent_id) conflict.
        """

    async def get_namespace(self, tenant_id: str, namespace_id: str) -> dict | None:
        """Return namespace dict for this tenant or None if not found / wrong tenant."""

    async def get_namespace_access(
        self, tenant_id: str, namespace_id: str, agent_id: str
    ) -> dict | None:
        """Return the namespace's policies plus this agent's grant in one query.

        None if the namespace does not exist or belongs to another tenant.
        Otherwise: {read_policy, write_policy, is_member, can_read, can_write}
        — can_read/can_write are False when the agent has no grant row.
        """

    async def list_namespaces(self, tenant_id: str) -> list[dict]:
        """Return all namespaces for this tenant, sorted by name.

        Each dict has: namespace_id, name, read_policy, write_policy, created_at,
        and agents: [{agent_id, can_read, can_write}].
        """

    async def list_namespace_agents(
        self, tenant_id: str, namespace_id: str
    ) -> list[dict]:
        """Return [{agent_id, can_read, can_write}] for this namespace.

        Scoped to tenant_id — returns [] if the namespace does not belong to it.
        """

    async def remove_namespace_agent(
        self, tenant_id: str, namespace_id: str, agent_id: str
    ) -> bool:
        """Delete grant row. Returns True if a row was removed.

        Scoped to tenant_id — returns False if the namespace does not belong to it.
        """

    async def list_grant_agent_ids(self, tenant_id: str) -> list[str]:
        """Agents granted any space in this tenant."""
        ...

    async def remove_agent_grants(self, tenant_id: str, agent_id: str) -> int:
        """Remove this agent's grants in the tenant. Returns rows removed."""
        ...

    async def delete_namespace(self, tenant_id: str, namespace_id: str) -> bool:
        """Delete a namespace. Grants cascade-delete; its memories revert to
        agent scope (actions.namespace_id is ON DELETE SET NULL).

        Scoped to tenant_id — returns False if not found / wrong tenant.
        """


@runtime_checkable
class PlatformStorage(Protocol):
    """Platform concerns: API keys, rate-limit counting, usage and query logs."""

    async def lookup_api_key(
        self, key_hash: str
    ) -> tuple[str, int, int | None, str | None] | None:
        """Return (tenant_id, api_key_id, rpm_limit, agent_id) or None.

        ``agent_id`` is None for a tenant-admin key, including every key
        created before agent binding. A non-null value binds the key to that
        agent. Callers that still return a 3-tuple are treated as unbound.
        """

    async def create_api_key(
        self,
        tenant_id: str,
        key_hash: str,
        label: str,
        *,
        agent_id: str | None = None,
    ) -> int:
        """Store a hashed API key for the tenant, creating the tenant row if
        needed (single transaction). The plaintext key is never persisted.

        ``agent_id=None`` stores a tenant-admin key. A non-null id binds it.
        """

    async def create_api_key_replacing_label(
        self,
        tenant_id: str,
        key_hash: str,
        label: str,
        *,
        agent_id: str | None = None,
    ) -> int:
        """Revoke active keys with this label in one transaction, then insert."""
        ...

    async def revoke_api_key(self, key_id: int) -> bool:
        """Set revoked_at = now() for the key. Returns True if found and revoked."""

    async def list_key_agent_ids(self, tenant_id: str) -> list[str]:
        """Agents with a live (not revoked) key."""
        ...

    async def revoke_agent_keys(self, tenant_id: str, agent_id: str) -> int:
        """Revoke every live key bound to this agent."""
        ...

    async def list_api_keys(self, tenant_id: str) -> list[dict]:
        """The tenant's keys, newest first: {id, label, agent_id, created_at,
        revoked_at}. ``agent_id`` is None for a tenant-admin key. Metadata
        only — never hashes (LIT-074)."""
        ...

    async def revoke_tenant_api_key(
        self, tenant_id: str, key_id: int, *, agent_id: str | None = None
    ) -> bool:
        """Tenant-scoped revoke (LIT-074) — a caller may only revoke keys of
        their own tenant. True if a live key was revoked."""
        ...

    async def get_service_status(self, tenant_id: str) -> dict:
        """Database health, migration revision, and tenant pending inbox count."""
        ...

    async def count_recent_requests(
        self, api_key_id: int, window_seconds: int = 60
    ) -> int:
        """Count usage_logs rows for this key within the last window_seconds."""

    async def log_usage(
        self, tenant_id: str, tool: str, api_key_id: int | None
    ) -> None:
        """Insert a usage log row. Best-effort — never raises."""

    async def log_query(
        self,
        tenant_id: str,
        *,
        agent_id: str,
        namespace_id: str | None,
        query_text: str,
        query_rf: dict | None,
        results: list[tuple[int, float]],
        top_k: int,
        session_id: str | None = None,
    ) -> None:
        """Insert a query_logs row plus one retrieval_results row per returned
        memory. `results` is the ranked [(action_id, final_score), ...] list.
        ``session_id`` is the optional client correlation id (LIT-039).
        Best-effort — never raises."""

    async def log_add_event(
        self,
        tenant_id: str,
        *,
        agent_id: str | None,
        namespace_id: str | None,
        action_id: int | None,
        session_id: str | None,
        source: str | None,
        rf: dict | None,
        salience: float | None,
        links_created: int | None,
        linked_action_ids: list[int] | None,
        duration_ms: int | None,
        fragment: bool | None = None,
        provenance: dict | None = None,
        api_key_id: int | None = None,
    ) -> None:
        """Insert one add_events audit row for a persisted memory (LIT-039).
        ``fragment`` is the LIT-042 guard verdict for document leaves.
        ``provenance`` (ADR-017) is the persist-time epistemic snapshot.
        Best-effort — never raises."""

    async def list_add_events(
        self,
        tenant_id: str,
        *,
        since_id: int = 0,
        limit: int = 100,
        descending: bool = False,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[dict]:
        """Read the add-side audit trail (LIT-068): add_events rows as dicts,
        ordered by id. Ascending ``id > since_id`` is the polling cursor;
        ``descending=True`` answers "current max id". Scope filters mirror
        listing semantics (namespace wins; agent implies namespace IS NULL)."""
        ...

    async def get_memory_trace(
        self, tenant_id: str, action_id: int, *, agent_id: str | None = None
    ) -> dict | None:
        """Full retrieval lineage for one memory: reference frame, the queries
        that retrieved it, and its linked memories. None if not found, wrong
        tenant, or ``agent_id`` is set and the row belongs to another agent.
        A miss and an agent mismatch are the same result."""

    async def list_queries(
        self, tenant_id: str, *, limit: int = 50, agent_id: str | None = None
    ) -> list[dict]:
        """Recent queries for the tenant, newest first."""


@runtime_checkable
class InboxStorage(Protocol):
    """Durable write queue backing the fast-ack pipeline (ADR-008).

    A memory add commits a raw row via ``enqueue_inbox`` before acking; the
    background worker claims rows FIFO, persists them, and completes (deletes)
    or fails them. Crash recovery resets orphaned 'processing' rows.
    """

    async def enqueue_inbox(
        self,
        tenant_id: str,
        agent_id: str,
        content: str,
        namespace_id: str | None,
        reference_frame: dict | None = None,
        *,
        kind: str = "memory",
        depth: int = 0,
        session_id: str | None = None,
        source: str | None = None,
        provenance: dict | None = None,
        topic_id: int | None = None,
        api_key_id: int | None = None,
    ) -> int:
        """Commit a raw work-item row (status='pending'); return its id. The
        durable ack point — cheap, no LLM/embedding. A caller-supplied
        ``reference_frame`` is stored for the worker to use verbatim.
        ``kind='document'`` (ADR-009) marks a node decomposed via self-enqueue;
        ``reference_frame`` then carries parent context and ``depth`` the level.
        ``session_id``/``source`` (LIT-039) ride to the worker for the
        add_events audit row.         ``provenance`` (ADR-017) rides the same way;
        for document rows it is document-level and inherited by every child.
        ``topic_id`` attaches the persisted action to that topic."""

    async def claim_inbox_batch(
        self, tenant_id: str, agent_id: str, limit: int
    ) -> list[dict]:
        """Atomically claim up to ``limit`` pending rows in FIFO (id) order,
        marking them 'processing'. Returns
        [{id, content, reference_frame, namespace_id, kind, depth,
        session_id, source, provenance, claim_generation, topic_id}, ...].
        Concurrent claimers never get the same row (FOR UPDATE SKIP LOCKED)."""

    async def complete_inbox(
        self, inbox_id: int, *, claim_generation: int | None = None
    ) -> bool:
        """Delete only an owned processing claim; False means ownership lost.

        The positive generation returned by claim_inbox_batch is required.
        Missing/invalid generations raise ValueError; storage failures raise.
        """
        raise NotImplementedError

    async def fail_inbox(
        self, inbox_id: int, error: str, *, claim_generation: int | None = None
    ) -> bool:
        """Fail only an owned processing claim; same fencing contract as complete."""
        raise NotImplementedError

    async def recover_stuck_inbox(
        self, tenant_id: str, agent_id: str, older_than_seconds: float
    ) -> int:
        """Reset 'processing' rows locked longer than the threshold back to
        'pending' (crashed-worker recovery). Returns the count reset."""

    async def count_pending_inbox(self, tenant_id: str, agent_id: str) -> int:
        """Number of rows still awaiting a claim (status='pending').

        Claim-visibility only — rows being processed are not counted. This
        narrow count is what ShortTermMemory.flush() loops on: its own
        worker drains pending rows, and a foreign process's 'processing'
        row must not spin that loop. For "has this agent's write landed"
        questions use count_inflight_inbox (LIT-076).
        """

    async def count_inflight_inbox(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        max_processing_age_seconds: float | None = None,
    ) -> int:
        """Number of rows not yet durably persisted (status 'pending' or
        'processing') — the write-visibility and busy-check count
        (LIT-076). 'failed' rows are terminal and not counted. With
        ``max_processing_age_seconds`` set, 'processing' rows locked longer
        than that are excluded — orphaned by ``recover_stuck_inbox``'s own
        definition, they are a dead worker's garbage, not writes in flight
        (unbounded is for write visibility, e.g. ``/viz/pending``)."""

    async def count_inflight_inbox_for_scope(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        max_processing_age_seconds: float | None = None,
    ) -> int:
        """In-flight rows destined for one memory scope (exactly one of
        ``agent_id`` / ``namespace_id`` set — the Dreamer scope rule). The
        sweep's busy-check: agent form counts ``namespace_id IS NULL`` rows
        only; namespace form counts that namespace's rows across all agents.
        Scope-granular so one agent's private write does not read every
        namespace as busy (PR #132 review); age bound as above."""


@runtime_checkable
class MemoryStore(
    MemoryStorage, NamespaceStorage, PlatformStorage, InboxStorage, Protocol
):
    """The full storage contract (memory + namespaces + platform + inbox).

    Implemented by PostgresMemoryStore. Consumers that only need one slice
    should annotate with the narrower protocol instead.
    """
