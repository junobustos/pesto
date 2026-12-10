"""Human-readable reasons stored on the memory receipt trail.

A receipt is assembled from the action row, the add_events row, supersedes
edges, and memory_events. These sentences are the ones dream passes write.
Callers may pass their own reason; blank input falls back to the default.
"""

from __future__ import annotations

REASON_MAX = 500

DREAM_SUPERSEDE_REASON = (
    "Dream pass: this note updates the same subject, so the older note "
    "was archived."
)
DREAM_MERGE_REASON = (
    "Dream pass: folded into a shorter note that still answers for these "
    "memories."
)
DREAM_PURGE_REASON = (
    "Dream pass: removed an unfinished note that never replaced anything."
)
DEFAULT_ARCHIVE_REASON = "Archived."
DEFAULT_DELETE_REASON = "Deleted."
DEFAULT_SUPERSEDE_REASON = "Marked as replacing an older memory."
# Undo supersede keeps the newer memory. It may still be true, and it may
# have replaced more than one older note. Hiding it is a separate delete.
UNDO_SUPERSEDE_RULE = (
    "The older note is active again. The newer note stays."
)

EVENT_TYPES = frozenset(
    {
        "add",
        "supersede",
        "archive",
        "merge",
        "delete",
        "restore",
        "undelete",
        "undo_supersede",
        "purge",
    }
)


def clean_reason(reason: str | None, *, default: str) -> str:
    """Strip a caller reason. Empty becomes ``default``. Longer than 500 is cut."""
    text = default if reason is None else str(reason).strip()
    if not text:
        text = default
    if len(text) > REASON_MAX:
        return text[:REASON_MAX]
    return text
