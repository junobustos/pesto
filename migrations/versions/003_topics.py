"""Topics, gist versions, pins, and typed memory relations.

Revision ID: pesto_003
Revises: pesto_002

A topic is a stable slug inside one namespace. Its current summary is an
actions row pointed at by current_gist_id and numbered by gist_revision.
Every summary that has been current is kept in topic_gist_versions and in
actions; nothing in this revision deletes those rows. Source memories are
attached through topic_memories and are not removed when the gist changes.

actions.pinned_at marks a memory that decay, archival, dream demotion, and
the janitor must leave in place. topics.pinned_at does the same for the
topic's current gist. memory_relations adds directed supersedes and
contradicts edges beside the existing untyped action_links table.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "pesto_003"
down_revision = "pesto_002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "actions",
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "topics",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column(
            "namespace_id",
            UUID(as_uuid=False),
            sa.ForeignKey("namespaces.namespace_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=True),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "current_gist_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "gist_revision",
            sa.Integer,
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("created_by_agent", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "namespace_id",
            "slug",
            name="uq_topics_tenant_namespace_slug",
        ),
        sa.CheckConstraint("gist_revision >= 0", name="ck_topics_gist_revision"),
        sa.CheckConstraint(
            "slug ~ '^[a-z0-9]+([._/-][a-z0-9]+)*$' AND char_length(slug) <= 200",
            name="ck_topics_slug",
        ),
    )
    op.create_table(
        "topic_gist_versions",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "topic_id",
            sa.BigInteger,
            sa.ForeignKey("topics.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column(
            "gist_action_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("gist_text", sa.Text, nullable=False),
        sa.Column("created_by_agent", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "topic_id", "revision", name="uq_topic_gist_versions_revision"
        ),
        sa.CheckConstraint("revision >= 1", name="ck_topic_gist_versions_revision"),
    )
    op.create_index(
        "idx_topic_gist_versions_topic", "topic_gist_versions", ["topic_id"]
    )
    op.create_index(
        "idx_topic_gist_versions_action", "topic_gist_versions", ["gist_action_id"]
    )
    op.create_table(
        "topic_memories",
        sa.Column(
            "topic_id",
            sa.BigInteger,
            sa.ForeignKey("topics.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "action_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attached_by_agent", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("topic_id", "action_id", name="pk_topic_memories"),
    )
    op.create_index("idx_topic_memories_action", "topic_memories", ["action_id"])
    op.create_table(
        "memory_relations",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column(
            "from_action_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "to_action_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relation_type", sa.String(32), nullable=False),
        sa.Column("created_by_agent", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "from_action_id",
            "to_action_id",
            "relation_type",
            name="uq_memory_relations_edge",
        ),
        sa.CheckConstraint(
            "from_action_id <> to_action_id", name="ck_memory_relations_distinct"
        ),
        sa.CheckConstraint(
            "relation_type IN ('supersedes', 'contradicts')",
            name="ck_memory_relations_type",
        ),
    )
    op.create_index("idx_memory_relations_from", "memory_relations", ["from_action_id"])
    op.create_index("idx_memory_relations_to", "memory_relations", ["to_action_id"])
    op.create_index("idx_memory_relations_tenant", "memory_relations", ["tenant_id"])
    op.add_column(
        "memory_inbox",
        sa.Column(
            "topic_id",
            sa.BigInteger,
            sa.ForeignKey("topics.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("idx_memory_inbox_topic", "memory_inbox", ["topic_id"])


def downgrade() -> None:
    op.drop_index("idx_memory_inbox_topic", table_name="memory_inbox")
    op.drop_column("memory_inbox", "topic_id")
    op.drop_index("idx_memory_relations_tenant", table_name="memory_relations")
    op.drop_index("idx_memory_relations_to", table_name="memory_relations")
    op.drop_index("idx_memory_relations_from", table_name="memory_relations")
    op.drop_table("memory_relations")
    op.drop_index("idx_topic_memories_action", table_name="topic_memories")
    op.drop_table("topic_memories")
    op.drop_index("idx_topic_gist_versions_action", table_name="topic_gist_versions")
    op.drop_index("idx_topic_gist_versions_topic", table_name="topic_gist_versions")
    op.drop_table("topic_gist_versions")
    op.drop_table("topics")
    op.drop_column("actions", "pinned_at")
