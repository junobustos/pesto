"""Whether a ranked memory is actually about the question.

Nearest-neighbor search always has a winner. A question the notes never
answer must come back empty, and a note that only shares a time word with
the question is not an answer. Age and occupation questions still match
first-person notes that never repeat the question's words.
"""

from __future__ import annotations

import re

from ..reference_frame.markers import is_age_statement, is_occupation_statement
from .links import normalize_tag
from .stance import memory_answers_query

# Whole-sentence cosine at or above this is treated as the same subject
# even when the wording does not overlap. Unrelated neighbors in the
# memory evals sit well below it; a gist-only text hit sits above it.
TEXT_SUPPORT = 0.45
# Linking-domain cosine that counts as the query naming this memory.
DOMAIN_SUPPORT = 0.55

_TOKEN = re.compile(r"[0-9A-Za-z]+")
_STOP = frozenset(
    {
        "a",
        "an",
        "the",
        "my",
        "our",
        "your",
        "his",
        "her",
        "their",
        "its",
        "of",
        "and",
        "or",
        "to",
        "in",
        "on",
        "at",
        "for",
        "with",
        "from",
        "by",
        "as",
        "if",
        "so",
        "but",
        "not",
        "no",
        "is",
        "am",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "i",
        "me",
        "we",
        "you",
        "it",
        "he",
        "she",
        "they",
        "them",
        "this",
        "that",
        "these",
        "those",
        "do",
        "did",
        "does",
        "what",
        "when",
        "where",
        "who",
        "whom",
        "whose",
        "which",
        "why",
        "how",
        "can",
        "could",
        "would",
        "should",
        "has",
        "have",
        "had",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "about",
        "into",
        "than",
        "then",
        "there",
        "here",
        "just",
        "also",
        "any",
        "all",
        "some",
        "please",
        "tell",
        "know",
        "need",
        "want",
    }
)
_TIME = frozenset(
    {
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "yesterday",
        "today",
        "tomorrow",
        "tonight",
        "morning",
        "evening",
        "night",
        "week",
        "month",
        "year",
        "now",
        "then",
        "ago",
        "last",
        "next",
        "past",
        "present",
        "future",
    }
)
_AGE_ASK = re.compile(r"\b(?:how old|what(?:'s| is) .{0,40} age|years old)\b", re.I)
_ROLE_ASK = re.compile(
    r"\b(?:occupation|job title|for a living|what does .{0,40} do)\b",
    re.I,
)
_PAST_ASK = re.compile(
    r"\b(?:was|were|did|had been|previously|formerly|used to|ago|"
    r"yesterday|last (?:year|month|week)|in (?:january|february|march|"
    r"april|may|june|july|august|september|october|november|december))\b",
    re.I,
)


def query_seeks_past(query_text: str | None, query_rf: dict | None = None) -> bool:
    """True when the question asks for an earlier value, including after archive."""
    scopes = []
    if query_rf:
        raw = query_rf.get("temporal_scope") or []
        if isinstance(raw, str):
            raw = [raw]
        scopes = [str(item).strip().casefold() for item in raw]
    if "past" in scopes:
        return True
    return bool(query_text and _PAST_ASK.search(query_text))


def _tokens(text: str) -> set[str]:
    found: set[str] = set()
    for raw in _TOKEN.findall(text or ""):
        folded = raw.casefold()
        if folded in _STOP or len(folded) < 2:
            continue
        stemmed = normalize_tag(folded)
        if stemmed:
            found.add(stemmed[0] if len(stemmed) == 1 else " ".join(stemmed))
        found.add(folded)
    return found


def _content_terms(query: str) -> tuple[set[str], set[str]]:
    tokens = _tokens(query)
    timed = {token for token in tokens if token in _TIME}
    distinctive = tokens - timed
    return distinctive, timed


def _overlaps(terms: set[str], memory_tokens: set[str]) -> bool:
    if terms & memory_tokens:
        return True
    # "visit" / "visited", "table" / "tables" after a light stem.
    for term in terms:
        for token in memory_tokens:
            if (
                len(term) >= 4
                and len(token) >= 4
                and (token.startswith(term) or term.startswith(token))
            ):
                return True
    return False


def hit_is_supported(
    *,
    query_text: str | None,
    memory_text: str,
    text_score: float | None,
    domain_scores: dict[str, float] | None,
    provenance: dict | None = None,
) -> bool:
    """True when this memory is eligible to answer ``query_text``."""
    if not memory_answers_query(memory_text, query_text, provenance):
        return False
    if not query_text or not query_text.strip():
        return True
    if _AGE_ASK.search(query_text) and is_age_statement(memory_text):
        return True
    if _ROLE_ASK.search(query_text) and (
        is_occupation_statement(memory_text)
        or bool(re.search(r"\b(?:job|role|occupation)\b", memory_text, re.I))
    ):
        return True
    distinctive, timed = _content_terms(query_text)
    memory_tokens = _tokens(memory_text)
    if distinctive and _overlaps(distinctive, memory_tokens):
        return True
    if not distinctive and timed and _overlaps(timed, memory_tokens):
        return True
    if text_score is not None and text_score >= TEXT_SUPPORT:
        return True
    # Constraints often hold a month or a date. A shared March is not
    # evidence that a galley note answers a lens question.
    linking = 0.0
    for domain in ("goals", "entities"):
        linking = max(linking, float((domain_scores or {}).get(domain) or 0.0))
    return linking >= DOMAIN_SUPPORT
