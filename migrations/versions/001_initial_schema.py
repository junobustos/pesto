"""Complete schema for a new Pesto database.

Revision ID: pesto_001
Revises: None

Creates all tables, indexes, and constraints for Pesto's first release. Keep
these definitions independent of application metadata so future model changes
cannot silently change the initial schema.
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "pesto_001"
down_revision = None
branch_labels = None
depends_on = None

EMBEDDING_DIMENSION = 384
_DOMAIN_TABLES = (
    "action_goals",
    "action_entities",
    "action_emotional_valence",
    "action_temporal_scope",
    "action_constraints",
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "tenants",
        sa.Column("tenant_id", sa.String(255), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "tenant_id",
            sa.String(255),
            sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("label", sa.String(255)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("requests_per_minute", sa.Integer),
    )
    op.create_table(
        "namespaces",
        sa.Column(
            "namespace_id",
            UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            sa.String(255),
            sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column(
            "read_policy",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'grant'"),
        ),
        sa.Column(
            "write_policy",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'grant'"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_id", "name", name="uq_namespaces_tenant_name"),
    )
    op.create_table(
        "namespace_agent_grants",
        sa.Column(
            "namespace_id",
            UUID(as_uuid=False),
            sa.ForeignKey("namespaces.namespace_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_id", sa.String(255), nullable=False),
        sa.Column(
            "can_read", sa.Boolean, nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "can_write", sa.Boolean, nullable=False, server_default=sa.text("false")
        ),
        sa.PrimaryKeyConstraint("namespace_id", "agent_id"),
    )
    op.create_table(
        "actions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("agent_id", sa.String(255), server_default=sa.text("'default'")),
        sa.Column("action_text", sa.Text, nullable=False),
        sa.Column("field", sa.String(50)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("salience", sa.Float, nullable=False, server_default=sa.text("0.5")),
        sa.Column(
            "retrieval_count", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column("last_retrieved_at", sa.DateTime(timezone=True)),
        sa.Column(
            "namespace_id",
            UUID(as_uuid=False),
            sa.ForeignKey("namespaces.namespace_id", ondelete="SET NULL"),
        ),
        sa.Column("text_embedding", Vector(EMBEDDING_DIMENSION)),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.Column("replayed_at", sa.DateTime(timezone=True)),
        # NULL means no provenance claim; never invent a default claim.
        sa.Column("provenance", JSONB),
        sa.CheckConstraint(
            "salience >= 0.0 AND salience <= 1.0", name="ck_actions_salience"
        ),
    )
    op.create_index("idx_actions_tenant_agent", "actions", ["tenant_id", "agent_id"])
    op.create_index("idx_actions_tenant_field", "actions", ["tenant_id", "field"])
    op.create_index("idx_actions_namespace", "actions", ["tenant_id", "namespace_id"])
    op.create_index(
        "idx_actions_text_embedding",
        "actions",
        ["text_embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"text_embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "idx_actions_live",
        "actions",
        ["tenant_id", "agent_id"],
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.create_table(
        "action_links",
        sa.Column(
            "action_id_1",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "action_id_2",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("action_id_1", "action_id_2"),
        sa.CheckConstraint("action_id_1 < action_id_2", name="ck_action_links_ordered"),
    )
    op.create_index("idx_action_links_id1", "action_links", ["action_id_1"])
    op.create_index("idx_action_links_id2", "action_links", ["action_id_2"])
    for name in _DOMAIN_TABLES:
        op.create_table(
            name,
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "action_id",
                sa.Integer,
                sa.ForeignKey("actions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("value", sa.Text, nullable=False),
            sa.Column("embedding", Vector(EMBEDDING_DIMENSION)),
        )
        op.create_index(
            f"idx_{name}_embedding",
            name,
            ["embedding"],
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        )
    op.create_table(
        "usage_logs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("api_key_id", sa.Integer, sa.ForeignKey("api_keys.id")),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("tool", sa.String(50), nullable=False),
        sa.Column(
            "timestamp", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_index("idx_usage_logs_tenant", "usage_logs", ["tenant_id", "timestamp"])
    op.create_index("idx_usage_logs_key", "usage_logs", ["api_key_id", "timestamp"])
    op.create_table(
        "query_logs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("agent_id", sa.String(255), nullable=False),
        sa.Column("namespace_id", UUID(as_uuid=False)),
        sa.Column("query_text", sa.Text, nullable=False),
        sa.Column("query_rf", JSONB),
        sa.Column("top_k", sa.Integer, nullable=False),
        sa.Column(
            "result_count", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("session_id", sa.String(255)),
    )
    op.create_index("idx_query_logs_tenant", "query_logs", ["tenant_id", "created_at"])
    op.create_table(
        "retrieval_results",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "query_log_id",
            sa.BigInteger,
            sa.ForeignKey("query_logs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "action_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("final_score", sa.Float),
    )
    op.create_index("idx_retrieval_results_action", "retrieval_results", ["action_id"])
    op.create_index(
        "idx_retrieval_results_query", "retrieval_results", ["query_log_id"]
    )
    op.create_table(
        "memory_inbox",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column(
            "agent_id",
            sa.String(255),
            nullable=False,
            server_default=sa.text("'default'"),
        ),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("reference_frame", JSONB),
        sa.Column("namespace_id", UUID(as_uuid=False)),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default=sa.text("'pending'")
        ),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("error", sa.Text),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column(
            "kind", sa.String(16), nullable=False, server_default=sa.text("'memory'")
        ),
        sa.Column("depth", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("session_id", sa.String(255)),
        sa.Column("source", sa.String(32)),
        sa.Column("provenance", JSONB),
    )
    op.create_index("idx_memory_inbox_claim", "memory_inbox", ["status", "id"])
    op.create_table(
        "add_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("agent_id", sa.String(255)),
        sa.Column("namespace_id", UUID(as_uuid=False)),
        # Deleting a memory must not erase its audit trail.
        sa.Column(
            "action_id", sa.Integer, sa.ForeignKey("actions.id", ondelete="SET NULL")
        ),
        sa.Column("session_id", sa.String(255)),
        sa.Column("source", sa.String(32)),
        sa.Column("rf", JSONB),
        sa.Column("salience", sa.Float),
        sa.Column("links_created", sa.Integer),
        sa.Column("linked_action_ids", JSONB),
        sa.Column("fragment", sa.Boolean),
        sa.Column("duration_ms", sa.Integer),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("provenance", JSONB),
    )
    op.create_index(
        "idx_add_events_tenant", "add_events", ["tenant_id", sa.text("created_at DESC")]
    )
    op.create_index("idx_add_events_action", "add_events", ["action_id"])
    op.create_table(
        "memory_derivations",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column(
            "derived_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "kind",
            sa.String(24),
            nullable=False,
            server_default=sa.text("'consolidation'"),
        ),
        sa.Column("run_id", sa.String(36)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "derived_id", "source_id", name="uq_memory_derivations_pair"
        ),
    )
    op.create_index(
        "idx_memory_derivations_derived", "memory_derivations", ["derived_id"]
    )
    op.create_index(
        "idx_memory_derivations_source", "memory_derivations", ["source_id"]
    )
    op.create_index("idx_memory_derivations_run", "memory_derivations", ["run_id"])
    op.create_table(
        "dream_runs",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("agent_id", sa.String(255)),
        sa.Column("namespace_id", UUID(as_uuid=False)),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default=sa.text("'running'")
        ),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column(
            "pending_gist_ids",
            JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("report", JSONB),
    )
    op.create_index(
        "idx_dream_runs_tenant", "dream_runs", ["tenant_id", sa.text("started_at DESC")]
    )
    op.create_index("idx_dream_runs_status", "dream_runs", ["status", "started_at"])
    # NULL scope columns must conflict too: one running dream per scope.
    op.create_index(
        "uq_dream_runs_active_scope",
        "dream_runs",
        [
            "tenant_id",
            sa.text("coalesce(agent_id, '')"),
            sa.text("coalesce(namespace_id::text, '')"),
        ],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )


def downgrade() -> None:
    # Reverse dependency order. Dropping a table drops its own indexes.
    # Leave the vector extension installed: other schemas may use it.
    for name in (
        "dream_runs",
        "memory_derivations",
        "add_events",
        "memory_inbox",
        "retrieval_results",
        "query_logs",
        "usage_logs",
        *reversed(_DOMAIN_TABLES),
        "action_links",
        "actions",
        "namespace_agent_grants",
        "namespaces",
        "api_keys",
        "tenants",
    ):
        op.drop_table(name)
