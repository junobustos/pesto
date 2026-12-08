"""Topic gist rebuild leases and dream-overwrite policy.

Revision ID: pesto_004
Revises: pesto_003

A topic rebuild is claimed one row at a time (FOR UPDATE SKIP LOCKED) and
finished only while that claim generation is still the owner. New columns
record who published the current gist and whether dream may replace a pinned
or manually written gist. Existing gists keep a NULL origin, which readers
treat as manual.
"""

import sqlalchemy as sa
from alembic import op

revision = "pesto_004"
down_revision = "pesto_003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("topics", sa.Column("gist_origin", sa.String(16), nullable=True))
    op.add_column(
        "topics",
        sa.Column(
            "allow_dream_overwrite",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "topics",
        sa.Column(
            "rebuild_state",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'idle'"),
        ),
    )
    op.add_column(
        "topics",
        sa.Column(
            "rebuild_generation",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "topics",
        sa.Column("rebuild_locked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "topics",
        sa.Column(
            "rebuild_dirty",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column("topics", sa.Column("rebuild_error", sa.Text(), nullable=True))
    op.add_column(
        "topics",
        sa.Column("rebuild_base_revision", sa.Integer(), nullable=True),
    )
    op.add_column(
        "topics",
        sa.Column("rebuild_source_fingerprint", sa.Text(), nullable=True),
    )
    op.create_index("idx_topics_rebuild_state", "topics", ["rebuild_state"])


def downgrade() -> None:
    op.drop_index("idx_topics_rebuild_state", table_name="topics")
    op.drop_column("topics", "rebuild_source_fingerprint")
    op.drop_column("topics", "rebuild_base_revision")
    op.drop_column("topics", "rebuild_error")
    op.drop_column("topics", "rebuild_dirty")
    op.drop_column("topics", "rebuild_locked_at")
    op.drop_column("topics", "rebuild_generation")
    op.drop_column("topics", "rebuild_state")
    op.drop_column("topics", "allow_dream_overwrite")
    op.drop_column("topics", "gist_origin")
