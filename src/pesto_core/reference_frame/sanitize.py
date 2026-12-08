"""Drop instruction echoes and placeholder slot-fillers from a frame.

The reference frame is shown to the person who saved the memory. A small
model asked to fill six slots often writes the task instead of the
sentence ("mention the person", "no specific constraints mentioned").
Those strings are not tags. Emotional words such as "positive" are kept
when they arrive in emotional_valence; they are not goals, names, or limits.
"""

from __future__ import annotations

import re

# Whole-value fillers. Compared after casefold and surrounding punctuation.
_PLACEHOLDERS = frozenset(
    {
        "none",
        "n/a",
        "na",
        "null",
        "nil",
        "unknown",
        "unspecified",
        "not specified",
        "not mentioned",
        "no specific constraints mentioned",
        "no specific constraints",
        "no constraints",
        "no constraints mentioned",
        "no specific constraint mentioned",
        "understand the sentiment of the statement",
        "understand the sentiment",
        "identify any potential reference frame",
        "identify the reference frame",
        "determine the field of application",
        "determine the field",
    }
)

# "mention the person", "express relationship status", "describe X",
# "identify any potential reference frame", "understand the sentiment...".
_INSTRUCTION_RE = re.compile(
    r"^(mention|express|describe|identify|determine|understand|infer|"
    r"extract|classify|analyze|analyse)\b",
    re.IGNORECASE,
)

# Closed vocabularies. Fine in emotional_valence or temporal_scope.
# In goals, entities, or constraints they are not a shared subject, and
# an exact match would link unrelated memories.
_CLOSED_VOCABULARY = frozenset(
    {
        "positive",
        "negative",
        "neutral",
        "past",
        "present",
        "future",
        # Field names are a category, not a person, thing, or limit.
        "work",
        "personal",
        "social",
    }
)

# "be nervous" restates a feeling. It is not a purpose.
_BE_ONLY = re.compile(r"^be\s+\w+$", re.IGNORECASE)


def _folded(value: str) -> str:
    return " ".join(value.strip().strip("\"'`").split()).strip(" .").casefold()


def is_placeholder(value: str) -> bool:
    """True when the string is empty, a filler, or an extraction instruction."""
    folded = _folded(value)
    if not folded:
        return True
    if folded in _PLACEHOLDERS or folded.startswith("no specific"):
        return True
    return _INSTRUCTION_RE.match(folded) is not None


def is_closed_vocabulary(value: str) -> bool:
    """True for polarity and tense words that are not a subject tag."""
    return _folded(value) in _CLOSED_VOCABULARY


def sanitize_values(values: list[str], *, linking: bool) -> list[str]:
    """Drop placeholders. Linking slots also drop polarity and tense words.

    Order is preserved. Duplicates after sanitation collapse to the first.
    """
    kept: list[str] = []
    for value in values:
        if is_placeholder(value):
            continue
        if linking and is_closed_vocabulary(value):
            continue
        if linking and _BE_ONLY.match(_folded(value)):
            continue
        if value not in kept:
            kept.append(value)
    return kept
