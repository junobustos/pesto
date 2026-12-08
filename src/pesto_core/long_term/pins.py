"""Which action rows forgetting is not allowed to touch.

A row is protected when its own ``pinned_at`` is set, or when it is the
current gist of a topic whose ``pinned_at`` is set. Unpinning clears the
corresponding timestamp and the row returns to ordinary decay, archival,
dream demotion, and janitor deletion.
"""

from __future__ import annotations

from sqlalchemy import or_, select

from .schema import topics


def action_is_protected(action_table, tenant_id: str):
    """Boolean SQL expression for one action row in ``tenant_id``."""
    pinned_topic_gists = select(topics.c.current_gist_id).where(
        topics.c.tenant_id == tenant_id,
        topics.c.pinned_at.is_not(None),
        topics.c.current_gist_id.is_not(None),
    )
    return or_(
        action_table.c.pinned_at.is_not(None),
        action_table.c.id.in_(pinned_topic_gists),
    )
