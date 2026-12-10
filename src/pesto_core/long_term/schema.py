"""SQLAlchemy Core table definitions for LTM persistence."""

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

# Embedding dimension (e.g. all-MiniLM-L6-v2). Configurable via migration if needed.
EMBEDDING_DIMENSION = 384

# agent_id recorded for a namespace gist synthesized from several agents' shared
# memories — "no single agent authored this" (ADR-015). Lives here (not in
# consolidation/) because store queries must know it too: it is not a real
# agent space and is excluded from list_agents.
DREAM_AGENT_SENTINEL = "__dream__"

DOMAIN_TABLES = (
    "action_goals",
    "action_entities",
    "action_emotional_valence",
    "action_temporal_scope",
    "action_constraints",
)

metadata = MetaData()

tenants = Table(
    "tenants",
    metadata,
    Column("tenant_id", String(255), primary_key=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

api_keys = Table(
    "api_keys",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("key_hash", String(64), nullable=False, unique=True),
    Column(
        "tenant_id",
        String(255),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("label", String(255)),
    # NULL = tenant-admin / legacy key (may act as any agent_id). A non-null
    # value binds the key to exactly that agent. Existing rows stay NULL.
    Column("agent_id", String(255), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("requests_per_minute", Integer, nullable=True),
)

namespaces = Table(
    "namespaces",
    metadata,
    Column(
        "namespace_id",
        UUID(as_uuid=False),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    ),
    Column(
        "tenant_id",
        String(255),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("name", Text, nullable=False),
    Column("read_policy", String(20), nullable=False, server_default=text("'grant'")),
    Column("write_policy", String(20), nullable=False, server_default=text("'grant'")),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    UniqueConstraint("tenant_id", "name", name="uq_namespaces_tenant_name"),
)

namespace_agent_grants = Table(
    "namespace_agent_grants",
    metadata,
    Column(
        "namespace_id",
        UUID(as_uuid=False),
        ForeignKey("namespaces.namespace_id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("agent_id", String(255), nullable=False),
    Column("can_read", Boolean, nullable=False, server_default=text("true")),
    Column("can_write", Boolean, nullable=False, server_default=text("false")),
    PrimaryKeyConstraint("namespace_id", "agent_id"),
)

actions = Table(
    "actions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column("agent_id", String(255), server_default=text("'default'")),
    Column("action_text", Text, nullable=False),
    Column("field", String(50)),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("salience", Float, nullable=False, server_default=text("0.5")),
    CheckConstraint("salience >= 0.0 AND salience <= 1.0", name="ck_actions_salience"),
    Column("retrieval_count", Integer, nullable=False, server_default=text("0")),
    Column("last_retrieved_at", DateTime(timezone=True)),
    Column(
        "namespace_id",
        UUID(as_uuid=False),
        ForeignKey("namespaces.namespace_id", ondelete="SET NULL"),
        nullable=True,
    ),
    # Whole-sentence gist embedding (ADR-013) — computed once at encode time;
    # powers the capped text vote in activation retrieval. Rows without a
    # text embedding simply don't participate in the gist channel.
    Column("text_embedding", Vector(EMBEDDING_DIMENSION)),
    # Dormancy / soft archive (ADR-015 Phase 1). NULL = live; SET = demoted by a
    # dream consolidation pass. Dormant rows are excluded from every activation
    # pool and listing but remain in the table, recoverable. Forgetting is lossy
    # compression, never deletion — a memory is only archived after a validated
    # covering gist exists (the replay-validation gate).
    Column("archived_at", DateTime(timezone=True), nullable=True),
    # Soft delete. NULL = not deleted. SET hides the row from search, listings,
    # and the map the same way an archive does, and a later purge is the only
    # hard delete. Undo clears this column. Distinct from archived_at so
    # restoring a delete does not un-archive, and restoring an archive does
    # not undelete.
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    # Dream-replay strengthening (ADR-015 Phase 2 step 5). Set when a dream
    # pass's replay gate saw this memory still ranking well for historical
    # queries. Kept separate from last_retrieved_at and never touching
    # retrieval_count: dream traffic must stay distinguishable from real
    # rehearsal and only ever counts at REPLAY_WEIGHT (salience.py).
    Column("replayed_at", DateTime(timezone=True), nullable=True),
    # Epistemic provenance (ADR-017): caller-asserted claim about how this
    # memory came to be believed (source_type/source_id/confidence/
    # evidence_count/verified). Open/versioned payload — richer uncertainty
    # representations arrive without a migration. NULL = no claim was made
    # (numerically neutral in scoring); never backfilled — a fabricated
    # default would corrupt post-hoc poisoning audits.
    Column("provenance", JSONB, nullable=True),
    # Pin: while set, decay, dream demotion, janitor deletion, and archival
    # leave this row alone. NULL restores normal forgetting. A topic's current
    # gist is also protected while the topic itself is pinned, even if this
    # column is later cleared (see topics.pinned_at).
    Column("pinned_at", DateTime(timezone=True), nullable=True),
)

Index("idx_actions_tenant_agent", actions.c.tenant_id, actions.c.agent_id)
Index("idx_actions_tenant_field", actions.c.tenant_id, actions.c.field)
Index("idx_actions_namespace", actions.c.tenant_id, actions.c.namespace_id)
Index(
    "idx_actions_text_embedding",
    actions.c.text_embedding,
    postgresql_using="hnsw",
    postgresql_ops={"text_embedding": "vector_cosine_ops"},
)
# Partial index over rows that still participate in search and listings.
# Both timestamps are null: not archived and not soft-deleted.
Index(
    "idx_actions_live",
    actions.c.tenant_id,
    actions.c.agent_id,
    postgresql_where=text("archived_at IS NULL AND deleted_at IS NULL"),
)

action_links = Table(
    "action_links",
    metadata,
    Column(
        "action_id_1",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "action_id_2",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    PrimaryKeyConstraint("action_id_1", "action_id_2"),
    CheckConstraint("action_id_1 < action_id_2", name="ck_action_links_ordered"),
)

Index("idx_action_links_id1", action_links.c.action_id_1)
Index("idx_action_links_id2", action_links.c.action_id_2)

# memory_derivations: provenance for consolidation (ADR-015 Phase 1). One row per
# (derived memory, source memory) pair — links a gist produced by a dream pass to
# each memory it was synthesized from. Also the substrate for ADR-009 document
# gist-node persistence. Both FKs cascade on delete: dropping a source or the
# derived memory removes the provenance edge (the surviving memory stands alone).
memory_derivations = Table(
    "memory_derivations",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column(
        "derived_id",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "source_id",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    # Derivation kind: 'consolidation' (NREM gist) is the only v1 producer;
    # future producers (e.g. 'schema', 'document') reuse the same table.
    Column("kind", String(24), nullable=False, server_default=text("'consolidation'")),
    # Which dream() call produced this edge (#adr-review, 2026-07-07) — audit
    # trail for tracing a gist back to its run. Nullable: not every producer
    # of this table is a dream pass (future 'schema'/'document' kinds).
    Column("run_id", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    UniqueConstraint("derived_id", "source_id", name="uq_memory_derivations_pair"),
)

Index("idx_memory_derivations_derived", memory_derivations.c.derived_id)
Index("idx_memory_derivations_source", memory_derivations.c.source_id)
Index("idx_memory_derivations_run", memory_derivations.c.run_id)

# dream_runs: one row per Dreamer.dream() call (ADR-015 Phase 2 / ADR-016).
# Lifecycle + audit for consolidation passes. A stale 'running' row marks a
# crashed pass; pending_gist_ids makes each gist discoverable from the moment
# it is persisted — before its provenance edges exist — so an orphan from a
# crash mid-gate can be cleaned up (consolidation/janitor.py) instead of
# lingering as an unprovenanced memory.
dream_runs = Table(
    "dream_runs",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("tenant_id", String(255), nullable=False),
    # Exactly one of agent_id / namespace_id is set (the Dreamer scope rule).
    Column("agent_id", String(255), nullable=True),
    Column("namespace_id", UUID(as_uuid=False), nullable=True),
    Column("status", String(16), nullable=False, server_default=text("'running'")),
    Column("started_at", DateTime(timezone=True), server_default=func.now()),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    # Gists persisted by this run, appended as each is created. A pending id
    # with no memory_derivations row after the run died = orphan to delete.
    Column(
        "pending_gist_ids",
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    ),
    # DreamReport.as_dict() on completion; NULL while running or after a crash.
    Column("report", JSONB, nullable=True),
)

Index(
    "idx_dream_runs_tenant",
    dream_runs.c.tenant_id,
    dream_runs.c.started_at.desc(),
)
Index("idx_dream_runs_status", dream_runs.c.status, dream_runs.c.started_at)
# Per-scope dream lease: at most ONE running pass per tenant × scope, enforced
# by the database (start_dream_run turns the violation into "scope busy").
# Without it, the nightly sweep and a manual dream trigger racing on the same
# scope each persist their own gist for the same clusters — permanent
# duplicates. NULLs are coalesced because (tenant, agent, NULL) rows must
# conflict with each other, and Postgres unique indexes never see NULL as equal.
Index(
    "uq_dream_runs_active_scope",
    dream_runs.c.tenant_id,
    func.coalesce(dream_runs.c.agent_id, text("''")),
    func.coalesce(dream_runs.c.namespace_id.cast(Text), text("''")),
    unique=True,
    postgresql_where=text("status = 'running'"),
)

usage_logs = Table(
    "usage_logs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("api_key_id", Integer, ForeignKey("api_keys.id"), nullable=True),
    Column("tenant_id", String(255), nullable=False),
    Column("tool", String(50), nullable=False),
    Column("timestamp", DateTime(timezone=True), server_default=func.now()),
)

Index("idx_usage_logs_tenant", usage_logs.c.tenant_id, usage_logs.c.timestamp)
Index("idx_usage_logs_key", usage_logs.c.api_key_id, usage_logs.c.timestamp)

# query_logs: one row per retrieval (MCP or dashboard search). retrieval_results:
# one row per (query, returned memory) — powers per-memory retrieval lineage.
query_logs = Table(
    "query_logs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("namespace_id", UUID(as_uuid=False), nullable=True),
    Column("query_text", Text, nullable=False),
    Column("query_rf", JSONB, nullable=True),
    Column("top_k", Integer, nullable=False),
    Column("result_count", Integer, nullable=False, server_default=text("0")),
    # Optional client-supplied correlation id (LIT-039): joins a retrieval to
    # the memories the same agent wrote afterwards in the same session.
    Column("session_id", String(255), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

Index("idx_query_logs_tenant", query_logs.c.tenant_id, query_logs.c.created_at)

# add_events: one row per persisted memory, written by the inbox worker at
# persist time (LIT-039). The add-side counterpart of query_logs — captures the
# pipeline details (RF, salience, links) that don't exist yet at the fast-ack
# tool boundary. action_id is SET NULL on delete so deleting a memory never
# erases its audit trail.
add_events = Table(
    "add_events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=True),
    Column("namespace_id", UUID(as_uuid=False), nullable=True),
    Column(
        "action_id",
        Integer,
        ForeignKey("actions.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("session_id", String(255), nullable=True),
    # Originating tool: add_memory | add_memories_batch | add_documents | rest.
    Column("source", String(32), nullable=True),
    # api_keys.id of the caller that queued the memory. Null for rows written
    # before this column, for local stdio, and for dream. The secret is never
    # stored here.
    Column("api_key_id", Integer, nullable=True),
    Column("rf", JSONB, nullable=True),
    Column("salience", Float, nullable=True),
    Column("links_created", Integer, nullable=True),
    Column("linked_action_ids", JSONB, nullable=True),
    # Fragment-guard verdict for document leaves (LIT-042); NULL otherwise.
    Column("fragment", Boolean, nullable=True),
    Column("duration_ms", Integer, nullable=True),
    # Snapshot of the memory's epistemic provenance at persist time (ADR-017):
    # survives later consolidation/archival of the actions row, so poisoning
    # audits can always join who/when/channel with the claimed epistemic status.
    Column("provenance", JSONB, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

Index(
    "idx_add_events_tenant",
    add_events.c.tenant_id,
    add_events.c.created_at.desc(),
)
Index("idx_add_events_action", add_events.c.action_id)

retrieval_results = Table(
    "retrieval_results",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column(
        "query_log_id",
        BigInteger,
        ForeignKey("query_logs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "action_id",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("rank", Integer, nullable=False),
    Column("final_score", Float, nullable=True),
)

Index("idx_retrieval_results_action", retrieval_results.c.action_id)
Index("idx_retrieval_results_query", retrieval_results.c.query_log_id)

# memory_inbox: durable write queue (ADR-008). A memory add commits a raw row here
# (cheap, no LLM/embedding) before acking; the background worker decomposes + encodes
# it into actions/domain tables, then deletes the row. Closes the fast-ack data-loss
# window — nothing acked is lost across a crash. Successful rows are deleted (this is a
# queue, not a log); 'failed' rows are retained for inspection/recovery.
memory_inbox = Table(
    "memory_inbox",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False, server_default=text("'default'")),
    Column("content", Text, nullable=False),
    # Pre-supplied reference frame (eval seeding, demo, add(Memory)). NULL means
    # the worker generates it via the LLM. Stored durably so a crash never loses
    # a caller-supplied RF or forces nondeterministic regeneration.
    # For kind='document' rows (ADR-009) this column instead carries the PARENT
    # node's gist RF as decomposition context — `kind` disambiguates the two.
    Column("reference_frame", JSONB, nullable=True),
    Column("namespace_id", UUID(as_uuid=False), nullable=True),
    Column("status", String(16), nullable=False, server_default=text("'pending'")),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("error", Text, nullable=True),
    Column("locked_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    # Work-item discriminator (ADR-009): 'memory' = ordinary text add (default);
    # 'document' = a node the worker recursively decomposes by self-enqueuing.
    Column("kind", String(16), nullable=False, server_default=text("'memory'")),
    # Recursion depth for document decomposition (0 = the uploaded document).
    Column("depth", Integer, nullable=False, server_default=text("0")),
    # Session correlation + originating tool, threaded to the worker so the
    # add_events audit row can carry them (LIT-039). Both optional.
    Column("session_id", String(255), nullable=True),
    Column("source", String(32), nullable=True),
    # api_keys.id of the caller, copied onto add_events when the row is
    # persisted. Null when the add had no key.
    Column("api_key_id", Integer, nullable=True),
    # Epistemic provenance riding the fast-ack path to the worker (ADR-017).
    # For kind='document' rows this is document-level provenance, inherited by
    # every self-enqueued child and applied to every persisted leaf.
    Column("provenance", JSONB, nullable=True),
    # Optional topic to attach the persisted action to. Resolved at enqueue
    # (the slug is checked then) and applied in the same transaction as the
    # action insert. SET NULL if the topic is removed before the worker runs
    # so the memory still persists, just unattached.
    Column(
        "topic_id",
        BigInteger,
        ForeignKey("topics.id", ondelete="SET NULL"),
        nullable=True,
    ),
)

# Claim query filters status + orders by id; this index serves both.
Index("idx_memory_inbox_claim", memory_inbox.c.status, memory_inbox.c.id)
Index("idx_memory_inbox_topic", memory_inbox.c.topic_id)

# topics: a stable, addressable subject inside one namespace (a wiki page
# without a second store). The slug is the address (`rover`, `entities/rover`).
# current_gist_id points at the action holding the current summary. Old
# summaries stay in topic_gist_versions and in actions — gist updates archive
# the previous summary and never delete it, and never delete source memories.
topics = Table(
    "topics",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column(
        "namespace_id",
        UUID(as_uuid=False),
        ForeignKey("namespaces.namespace_id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("slug", Text, nullable=False),
    Column("title", Text, nullable=True),
    # Topic pin protects the current gist from decay, archival, dream, and
    # janitor deletion even if that gist action's own pinned_at is cleared.
    Column("pinned_at", DateTime(timezone=True), nullable=True),
    Column(
        "current_gist_id",
        Integer,
        ForeignKey("actions.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    # Compare-and-swap token for gist updates. 0 means no gist yet.
    Column("gist_revision", Integer, nullable=False, server_default=text("0")),
    # Who published the current gist: 'manual' (set_topic_gist) or 'dream'.
    # NULL means there is no gist yet. A NULL origin on an existing gist is
    # treated as manual — those rows were written before origins were stored.
    Column("gist_origin", String(16), nullable=True),
    # Opt-in. When false (the default), dream may create the first gist and
    # may replace a gist it previously published on an unpinned topic. It
    # does not replace a pinned topic's gist or a manually set gist.
    Column(
        "allow_dream_overwrite",
        Boolean,
        nullable=False,
        server_default=text("false"),
    ),
    # Per-topic rebuild lease. idle | pending | processing. A claim takes
    # pending (or idle, for an explicit rebuild) with FOR UPDATE SKIP LOCKED,
    # increments rebuild_generation, and may finish only while that generation
    # is still the processing owner.
    Column("rebuild_state", String(16), nullable=False, server_default=text("'idle'")),
    Column("rebuild_generation", Integer, nullable=False, server_default=text("0")),
    Column("rebuild_locked_at", DateTime(timezone=True), nullable=True),
    # Set when a memory attaches while a claim is in progress, so completion
    # re-queues instead of dropping the new source.
    Column("rebuild_dirty", Boolean, nullable=False, server_default=text("false")),
    Column("rebuild_error", Text, nullable=True),
    Column("rebuild_base_revision", Integer, nullable=True),
    Column("rebuild_source_fingerprint", Text, nullable=True),
    Column("created_by_agent", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now()),
    UniqueConstraint(
        "tenant_id", "namespace_id", "slug", name="uq_topics_tenant_namespace_slug"
    ),
    CheckConstraint("gist_revision >= 0", name="ck_topics_gist_revision"),
    CheckConstraint(
        "slug ~ '^[a-z0-9]+([._/-][a-z0-9]+)*$' AND char_length(slug) <= 200",
        name="ck_topics_slug",
    ),
)

Index("idx_topics_rebuild_state", topics.c.rebuild_state)

# Every gist that has ever been current. Rows are inserted, never deleted, by
# gist maintenance. superseded_at is set when a newer revision takes the pointer.
topic_gist_versions = Table(
    "topic_gist_versions",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column(
        "topic_id",
        BigInteger,
        ForeignKey("topics.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("revision", Integer, nullable=False),
    Column(
        "gist_action_id",
        Integer,
        ForeignKey("actions.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("gist_text", Text, nullable=False),
    Column("created_by_agent", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("superseded_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("topic_id", "revision", name="uq_topic_gist_versions_revision"),
    CheckConstraint("revision >= 1", name="ck_topic_gist_versions_revision"),
)

Index("idx_topic_gist_versions_topic", topic_gist_versions.c.topic_id)
Index("idx_topic_gist_versions_action", topic_gist_versions.c.gist_action_id)

# Membership of ordinary memories in a topic. The write path attaches a new
# action here in the same transaction that inserts it. Deleting a topic drops
# the membership rows only — the memories stay.
topic_memories = Table(
    "topic_memories",
    metadata,
    Column(
        "topic_id",
        BigInteger,
        ForeignKey("topics.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "action_id",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("attached_by_agent", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    PrimaryKeyConstraint("topic_id", "action_id", name="pk_topic_memories"),
)

Index("idx_topic_memories_action", topic_memories.c.action_id)

# Directed typed edges. action_links stays an untyped unordered pair; these
# rows say what the edge means. `from` supersedes `to`. `contradicts` is
# stored once, in the direction the writer recorded.
memory_relations = Table(
    "memory_relations",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column(
        "from_action_id",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "to_action_id",
        Integer,
        ForeignKey("actions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("relation_type", String(32), nullable=False),
    Column("created_by_agent", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    UniqueConstraint(
        "from_action_id",
        "to_action_id",
        "relation_type",
        name="uq_memory_relations_edge",
    ),
    CheckConstraint(
        "from_action_id <> to_action_id", name="ck_memory_relations_distinct"
    ),
    CheckConstraint(
        "relation_type IN ('supersedes', 'contradicts')",
        name="ck_memory_relations_type",
    ),
)

Index("idx_memory_relations_from", memory_relations.c.from_action_id)
Index("idx_memory_relations_to", memory_relations.c.to_action_id)
Index("idx_memory_relations_tenant", memory_relations.c.tenant_id)

# Append-only receipt trail. One row per explainable change to a memory:
# the add, a supersede, an archive, a merge, a soft delete, each undo, and
# a purge. memory_id is not a foreign key so the trail still names the
# memory after a purge. action_id is cleared when the actions row goes.
memory_events = Table(
    "memory_events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", String(255), nullable=False),
    Column("memory_id", Integer, nullable=False),
    Column(
        "action_id",
        Integer,
        ForeignKey("actions.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("event_type", String(32), nullable=False),
    Column("actor_agent", String(255), nullable=True),
    Column("actor_key_id", Integer, nullable=True),
    Column("session_id", String(255), nullable=True),
    Column("source", String(32), nullable=True),
    Column("reason", Text, nullable=True),
    Column("related_memory_id", Integer, nullable=True),
    Column("text_snapshot", Text, nullable=True),
    Column("memory_agent_id", String(255), nullable=True),
    Column("namespace_id", UUID(as_uuid=False), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    CheckConstraint(
        "event_type IN ('add', 'supersede', 'archive', 'merge', 'delete', "
        "'restore', 'undelete', 'undo_supersede', 'purge')",
        name="ck_memory_events_type",
    ),
)

Index(
    "idx_memory_events_memory",
    memory_events.c.tenant_id,
    memory_events.c.memory_id,
    memory_events.c.id,
)

# Domain tables: one per domain (goals, entities, emotional_valence, temporal_scope)
_domain_table_map: dict[str, Table] = {}

for _tname in DOMAIN_TABLES:
    _t = Table(
        _tname,
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column(
            "action_id",
            Integer,
            ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("value", Text, nullable=False),
        Column("embedding", Vector(EMBEDDING_DIMENSION)),
    )
    Index(
        f"idx_{_tname}_embedding",
        _t.c.embedding,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    _domain_table_map[_tname] = _t


def get_domain_table(name: str) -> Table:
    """Return the SQLAlchemy Table for a domain. Accepts 'goals' or 'action_goals'."""
    key = name if name.startswith("action_") else f"action_{name}"
    try:
        return _domain_table_map[key]
    except KeyError:
        raise ValueError(f"Unknown domain table: {name!r}") from None
