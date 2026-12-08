"""Bind API keys to an agent, leaving existing keys unbound.

Revision ID: pesto_002
Revises: pesto_001

``api_keys.agent_id`` NULL is a tenant-admin key: it may act as any agent.
That is the migration path for every key created before this revision, and
for keys minted without an agent id. A non-null value binds the key to that
agent. Rows are not backfilled.
"""

import sqlalchemy as sa
from alembic import op

revision = "pesto_002"
down_revision = "pesto_001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("agent_id", sa.String(255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("api_keys", "agent_id")
