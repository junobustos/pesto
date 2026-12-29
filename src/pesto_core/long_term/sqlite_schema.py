"""SQLite schema and migrations for the file-backed memory store.

The tables match the Postgres schema. Vectors are float32 blobs searched
with sqlite-vec cosine distance. JSON fields are TEXT and use JSON1.
UUIDs are generated in Python. Schema version lives in ``schema_migrations``.
"""

from __future__ import annotations

from pesto_core.long_term.schema import DOMAIN_TABLES, EMBEDDING_DIMENSION

# Current schema revision reported by get_service_status.
SQLITE_SCHEMA_REVISION = "sqlite_001"

_DOMAIN_DDL = "\n".join(
    f"""
CREATE TABLE IF NOT EXISTS {name} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_{name}_action ON {name}(action_id);
"""
    for name in DOMAIN_TABLES
)

SCHEMA_V1 = f"""
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tenants (
    tenant_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);

CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_hash TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    label TEXT,
    agent_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    revoked_at TEXT,
    requests_per_minute INTEGER
);

CREATE TABLE IF NOT EXISTS namespaces (
    namespace_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    read_policy TEXT NOT NULL DEFAULT 'grant',
    write_policy TEXT NOT NULL DEFAULT 'grant',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    UNIQUE (tenant_id, name)
);

CREATE TABLE IF NOT EXISTS namespace_agent_grants (
    namespace_id TEXT NOT NULL REFERENCES namespaces(namespace_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    can_read INTEGER NOT NULL DEFAULT 1,
    can_write INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (namespace_id, agent_id)
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    agent_id TEXT DEFAULT 'default',
    action_text TEXT NOT NULL,
    field TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    salience REAL NOT NULL DEFAULT 0.5 CHECK (salience >= 0.0 AND salience <= 1.0),
    retrieval_count INTEGER NOT NULL DEFAULT 0,
    last_retrieved_at TEXT,
    namespace_id TEXT REFERENCES namespaces(namespace_id) ON DELETE SET NULL,
    text_embedding BLOB,
    archived_at TEXT,
    deleted_at TEXT,
    replayed_at TEXT,
    provenance TEXT,
    pinned_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_actions_tenant_agent ON actions(tenant_id, agent_id);
CREATE INDEX IF NOT EXISTS idx_actions_tenant_field ON actions(tenant_id, field);
CREATE INDEX IF NOT EXISTS idx_actions_namespace ON actions(tenant_id, namespace_id);
CREATE INDEX IF NOT EXISTS idx_actions_live
    ON actions(tenant_id, agent_id)
    WHERE archived_at IS NULL AND deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS action_links (
    action_id_1 INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    action_id_2 INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    PRIMARY KEY (action_id_1, action_id_2),
    CHECK (action_id_1 < action_id_2)
);
CREATE INDEX IF NOT EXISTS idx_action_links_id1 ON action_links(action_id_1);
CREATE INDEX IF NOT EXISTS idx_action_links_id2 ON action_links(action_id_2);

CREATE TABLE IF NOT EXISTS memory_derivations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    derived_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'consolidation',
    run_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    UNIQUE (derived_id, source_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_derivations_derived
    ON memory_derivations(derived_id);
CREATE INDEX IF NOT EXISTS idx_memory_derivations_source
    ON memory_derivations(source_id);
CREATE INDEX IF NOT EXISTS idx_memory_derivations_run ON memory_derivations(run_id);

CREATE TABLE IF NOT EXISTS dream_runs (
    run_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    agent_id TEXT,
    namespace_id TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    finished_at TEXT,
    pending_gist_ids TEXT NOT NULL DEFAULT '[]',
    report TEXT
);
CREATE INDEX IF NOT EXISTS idx_dream_runs_tenant
    ON dream_runs(tenant_id, started_at);
CREATE INDEX IF NOT EXISTS idx_dream_runs_status ON dream_runs(status, started_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dream_runs_active_scope
    ON dream_runs(
        tenant_id,
        COALESCE(agent_id, ''),
        COALESCE(namespace_id, '')
    )
    WHERE status = 'running';

CREATE TABLE IF NOT EXISTS usage_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    api_key_id INTEGER REFERENCES api_keys(id),
    tenant_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_usage_logs_tenant ON usage_logs(tenant_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_usage_logs_key ON usage_logs(api_key_id, timestamp);

CREATE TABLE IF NOT EXISTS query_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    namespace_id TEXT,
    query_text TEXT NOT NULL,
    query_rf TEXT,
    top_k INTEGER NOT NULL,
    result_count INTEGER NOT NULL DEFAULT 0,
    session_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_query_logs_tenant ON query_logs(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS add_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    agent_id TEXT,
    namespace_id TEXT,
    action_id INTEGER REFERENCES actions(id) ON DELETE SET NULL,
    session_id TEXT,
    source TEXT,
    api_key_id INTEGER,
    rf TEXT,
    salience REAL,
    links_created INTEGER,
    linked_action_ids TEXT,
    fragment INTEGER,
    duration_ms INTEGER,
    provenance TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_add_events_tenant ON add_events(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_add_events_action ON add_events(action_id);

CREATE TABLE IF NOT EXISTS retrieval_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query_log_id INTEGER NOT NULL REFERENCES query_logs(id) ON DELETE CASCADE,
    action_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    rank INTEGER NOT NULL,
    final_score REAL
);
CREATE INDEX IF NOT EXISTS idx_retrieval_results_action
    ON retrieval_results(action_id);
CREATE INDEX IF NOT EXISTS idx_retrieval_results_query
    ON retrieval_results(query_log_id);

CREATE TABLE IF NOT EXISTS memory_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT 'default',
    content TEXT NOT NULL,
    reference_frame TEXT,
    namespace_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    locked_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    kind TEXT NOT NULL DEFAULT 'memory',
    depth INTEGER NOT NULL DEFAULT 0,
    session_id TEXT,
    source TEXT,
    api_key_id INTEGER,
    provenance TEXT,
    topic_id INTEGER REFERENCES topics(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_inbox_claim ON memory_inbox(status, id);
CREATE INDEX IF NOT EXISTS idx_memory_inbox_topic ON memory_inbox(topic_id);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    namespace_id TEXT NOT NULL REFERENCES namespaces(namespace_id) ON DELETE CASCADE,
    slug TEXT NOT NULL,
    title TEXT,
    pinned_at TEXT,
    current_gist_id INTEGER REFERENCES actions(id) ON DELETE RESTRICT,
    gist_revision INTEGER NOT NULL DEFAULT 0 CHECK (gist_revision >= 0),
    gist_origin TEXT,
    allow_dream_overwrite INTEGER NOT NULL DEFAULT 0,
    rebuild_state TEXT NOT NULL DEFAULT 'idle',
    rebuild_generation INTEGER NOT NULL DEFAULT 0,
    rebuild_locked_at TEXT,
    rebuild_dirty INTEGER NOT NULL DEFAULT 0,
    rebuild_error TEXT,
    rebuild_base_revision INTEGER,
    rebuild_source_fingerprint TEXT,
    created_by_agent TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    UNIQUE (tenant_id, namespace_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_topics_rebuild_state ON topics(rebuild_state);

CREATE TABLE IF NOT EXISTS topic_gist_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    gist_action_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE RESTRICT,
    gist_text TEXT NOT NULL,
    created_by_agent TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    superseded_at TEXT,
    UNIQUE (topic_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_topic_gist_versions_topic
    ON topic_gist_versions(topic_id);
CREATE INDEX IF NOT EXISTS idx_topic_gist_versions_action
    ON topic_gist_versions(gist_action_id);

CREATE TABLE IF NOT EXISTS topic_memories (
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    action_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    attached_by_agent TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    PRIMARY KEY (topic_id, action_id)
);
CREATE INDEX IF NOT EXISTS idx_topic_memories_action ON topic_memories(action_id);

CREATE TABLE IF NOT EXISTS memory_relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    from_action_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    to_action_id INTEGER NOT NULL REFERENCES actions(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL,
    created_by_agent TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    UNIQUE (from_action_id, to_action_id, relation_type),
    CHECK (from_action_id <> to_action_id),
    CHECK (relation_type IN ('supersedes', 'contradicts'))
);
CREATE INDEX IF NOT EXISTS idx_memory_relations_from
    ON memory_relations(from_action_id);
CREATE INDEX IF NOT EXISTS idx_memory_relations_to ON memory_relations(to_action_id);
CREATE INDEX IF NOT EXISTS idx_memory_relations_tenant
    ON memory_relations(tenant_id);

CREATE TABLE IF NOT EXISTS memory_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    memory_id INTEGER NOT NULL,
    action_id INTEGER REFERENCES actions(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    actor_agent TEXT,
    actor_key_id INTEGER,
    session_id TEXT,
    source TEXT,
    reason TEXT,
    related_memory_id INTEGER,
    text_snapshot TEXT,
    memory_agent_id TEXT,
    namespace_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
    CHECK (event_type IN (
        'add', 'supersede', 'archive', 'merge', 'delete',
        'restore', 'undelete', 'undo_supersede', 'purge'
    ))
);
CREATE INDEX IF NOT EXISTS idx_memory_events_memory
    ON memory_events(tenant_id, memory_id, id);

{_DOMAIN_DDL}
"""

# Ordered migrations. Each entry is (version, SQL script).
MIGRATIONS: tuple[tuple[str, str], ...] = ((SQLITE_SCHEMA_REVISION, SCHEMA_V1),)

EMBEDDING_DIM = EMBEDDING_DIMENSION
