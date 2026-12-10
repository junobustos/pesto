"""Receipt trail, soft delete, and the key that wrote a memory.

Revision ID: pesto_005
Revises: pesto_004

Existing rows stay live: deleted_at is null, and the new key columns are
null. memory_events starts empty. Old memories still have a receipt built
from actions, add_events, and memory_relations; they simply have no reason
text until the next change. The live-row index is rebuilt so search skips
soft-deleted rows. Downgrade restores the previous index before dropping
deleted_at, which that index mentions.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "pesto_005"
down_revision = "pesto_004"
branch_labels = None
depends_on = None

_EVENT_CHECK = (
    "event_type IN ('add', 'supersede', 'archive', 'merge', 'delete', "
    "'restore', 'undelete', 'undo_supersede', 'purge')"
)


def upgrade() -> None:
    op.add_column(
        "actions",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "add_events",
        sa.Column("api_key_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "memory_inbox",
        sa.Column("api_key_id", sa.Integer(), nullable=True),
    )
    op.drop_index("idx_actions_live", table_name="actions")
    op.create_index(
        "idx_actions_live",
        "actions",
        ["tenant_id", "agent_id"],
        postgresql_where=sa.text("archived_at IS NULL AND deleted_at IS NULL"),
    )
    op.create_table(
        "memory_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("memory_id", sa.Integer, nullable=False),
        sa.Column(
            "action_id",
            sa.Integer,
            sa.ForeignKey("actions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("actor_agent", sa.String(255), nullable=True),
        sa.Column("actor_key_id", sa.Integer, nullable=True),
        sa.Column("session_id", sa.String(255), nullable=True),
        sa.Column("source", sa.String(32), nullable=True),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("related_memory_id", sa.Integer, nullable=True),
        sa.Column("text_snapshot", sa.Text, nullable=True),
        sa.Column("memory_agent_id", sa.String(255), nullable=True),
        sa.Column("namespace_id", UUID(as_uuid=False), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.CheckConstraint(_EVENT_CHECK, name="ck_memory_events_type"),
    )
    op.create_index(
        "idx_memory_events_memory",
        "memory_events",
        ["tenant_id", "memory_id", "id"],
    )


def downgrade() -> None:
    op.drop_index("idx_memory_events_memory", table_name="memory_events")
    op.drop_table("memory_events")
    op.drop_index("idx_actions_live", table_name="actions")
    op.drop_column("actions", "deleted_at")
    op.create_index(
        "idx_actions_live",
        "actions",
        ["tenant_id", "agent_id"],
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.drop_column("memory_inbox", "api_key_id")
    op.drop_column("add_events", "api_key_id")
