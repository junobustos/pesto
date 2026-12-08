"""Deterministic fragment heuristics for document leaves (LIT-042).

The LLM splitter is prompted to emit self-contained, subject-bearing leaf
text, but prompts regress silently. ``looks_fragmentary`` is the code-level
backstop: cheap string heuristics that catch the failure shapes observed in
production — orphaned noun phrases ("Google ADK"), dangling lowercase clauses
("using LangGraph, Strands, LLMs, and vector search,"), and trailing-comma
fragments. The worker persists flagged leaves anyway (the guard must never
block ingestion) but logs a warning so regressions surface in logs, not in
bad search results.
"""

from __future__ import annotations

#: Leaves shorter than this can't be a self-contained proposition.
MIN_LEAF_LENGTH = 20

#: Lowercase lead words that mark a dangling clause, not a sentence.
_FRAGMENT_LEAD_WORDS = frozenset(
    {
        "and",
        "or",
        "but",
        "nor",
        "so",
        "yet",
        "with",
        "without",
        "using",
        "via",
        "for",
        "to",
        "of",
        "in",
        "on",
        "at",
        "by",
        "from",
        "as",
        "while",
        "including",
        "during",
        "under",
        "over",
        "between",
        "through",
        "across",
        "into",
        "onto",
        "per",
        "which",
        "that",
        "whose",
    }
)

_TERMINAL_PUNCTUATION = ".!?"
#: Characters that may legitimately follow the terminal punctuation.
_CLOSING_CHARS = "\"'”’`)]}"


def looks_fragmentary(text: str) -> bool:
    """True when ``text`` is fragment-shaped rather than a full proposition."""
    stripped = text.strip()
    if not stripped:
        return True
    if len(stripped) < MIN_LEAF_LENGTH:
        return True
    first_word = stripped.split(None, 1)[0]
    if first_word[0].islower() and (
        first_word.rstrip(",.;:").lower() in _FRAGMENT_LEAD_WORDS
    ):
        return True
    core = stripped.rstrip(_CLOSING_CHARS)
    if not core or core[-1] not in _TERMINAL_PUNCTUATION:
        return True
    return False
