"""Which reference-frame values become an action_links edge.

Two live memories in one scope link when a goal, an entity, or a constraint
overlaps. Overlap is the same tag after casefold, light punctuation folding,
and a simple singular stem, or the shorter tag is a whole-word span of the
longer one (``risotto`` inside ``mushroom risotto``, ``taco`` beside
``tacos``). A span needs a content token: at least three letters and not a
stopword, so ``a``, ``the``, and ``my`` never link a pair. Exact equality of
a real tag still links, including a short tag such as ``AI``.

``job`` and ``identity`` match only as a whole tag. They are cluster markers,
not prefixes, so ``job`` does not swallow ``job offer``. Feeling words and
the closed field and time vocabularies are not tags here. A tag whose every
token is a calendar or clock word is also not a subject: March does not
link a lens replacement to a galley menu. See
``reference_frame/markers.py`` for when those markers are written.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ..reference_frame.markers import EXACT_ONLY_TAGS
from ..reference_frame.sanitize import is_closed_vocabulary
from ..reference_frame.schemas import LINKING_DOMAINS

# Tokens shorter than this never count as the content of a partial span.
# Exact equality of a non-stopword tag still links ("AI" with "AI").
_MIN_PARTIAL_LEN = 3

_STOPWORDS = frozenset(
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
    }
)

# Surface forms that end in s and are not plurals. Stemming them would
# invent a different word ("status" -> "statu").
_NON_PLURAL_S = frozenset(
    {
        "status",
        "alias",
        "news",
        "series",
        "species",
        "chaos",
        "lens",
        "plus",
        "tennis",
        "analysis",
        "basis",
        "thesis",
        "campus",
        "focus",
        "bonus",
        "virus",
        "corpus",
        "this",
        "his",
        "its",
        "was",
        "has",
        "does",
        "is",
        "as",
        "bus",
    }
)

# A tag made only of these words is a time, not a shared subject.
_TEMPORAL_TOKENS = frozenset(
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
        "afternoon",
        "evening",
        "night",
        "noon",
        "midnight",
        "week",
        "month",
        "year",
        "daily",
        "weekly",
    }
)

_TOKEN_RE = re.compile(r"[0-9a-z]+", re.IGNORECASE)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")


def _stem(token: str) -> str:
    """Strip a trailing plural s. ``tacos`` -> ``taco``, ``cities`` -> ``city``."""
    if len(token) <= 3 or token in _NON_PLURAL_S:
        return token
    if token.endswith("ies"):
        return token[:-3] + "y"
    if token.endswith(("sses", "shes", "ches", "xes", "zes")):
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _singularize(token: str) -> str:
    stemmed = _stem(token)
    # "jobs" must not become the work marker, and "identities" must not
    # become the identity marker. The marker is the exact surface form.
    if stemmed in EXACT_ONLY_TAGS and token not in EXACT_ONLY_TAGS:
        return token
    return stemmed


def normalize_tag(value: str) -> tuple[str, ...]:
    """Tokens of one tag: casefold, drop a possessive s, singularize."""
    parts = _TOKEN_RE.findall(value.casefold())
    tokens: list[str] = []
    for part in parts:
        if part == "s" and tokens:
            continue
        tokens.append(_singularize(part))
    return tuple(tokens)


def is_temporal_tag(value: str) -> bool:
    """True when every token is a calendar, clock, or year word."""
    tokens = normalize_tag(value)
    if not tokens:
        return False
    return all(token in _TEMPORAL_TOKENS or _YEAR_RE.match(token) for token in tokens)


def _keep(norm: tuple[str, ...]) -> bool:
    """False for empty tags, stopword-only tags, and closed vocabularies."""
    if not norm:
        return False
    if len(norm) == 1 and is_closed_vocabulary(norm[0]):
        return False
    if all(token in _TEMPORAL_TOKENS or _YEAR_RE.match(token) for token in norm):
        return False
    return any(token not in _STOPWORDS for token in norm)


def _is_span(shorter: tuple[str, ...], longer: tuple[str, ...]) -> bool:
    width = len(shorter)
    if width == 0 or width > len(longer):
        return False
    return any(
        longer[index : index + width] == shorter
        for index in range(len(longer) - width + 1)
    )


def _content_token(token: str) -> bool:
    return len(token) >= _MIN_PARTIAL_LEN and token not in _STOPWORDS


def _norms_share(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    if left == right:
        return True
    if len(left) == len(right):
        return False
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    if len(shorter) == 1 and shorter[0] in EXACT_ONLY_TAGS:
        return False
    if not _is_span(shorter, longer):
        return False
    return any(_content_token(token) for token in shorter)


def tags_share(left: str, right: str) -> bool:
    """True when two linking-domain strings are the same subject.

    Exact tags match after normalization. A shorter tag also matches when
    it sits inside the longer one as a whole-word span and it contains a
    content token. Stopwords and the closed feeling/time/field words do not.
    """
    a = normalize_tag(left)
    b = normalize_tag(right)
    if not _keep(a) or not _keep(b):
        return False
    return _norms_share(a, b)


def _usable_norms(tags: Iterable[str]) -> list[tuple[str, ...]]:
    norms: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()
    for tag in tags:
        norm = normalize_tag(str(tag))
        if not _keep(norm) or norm in seen:
            continue
        seen.add(norm)
        norms.append(norm)
    return norms


def shares_any_tag(left: Iterable[str], right: Iterable[str]) -> bool:
    """True when any tag on the left overlaps any tag on the right."""
    right_norms = _usable_norms(right)
    if not right_norms:
        return False
    return any(_norms_share(a, b) for a in _usable_norms(left) for b in right_norms)


def linking_tags(frame: dict) -> set[str]:
    """Linking-domain strings on one frame. Valence and time are absent.

    Closed vocabulary that landed in a linking slot ("positive", "work")
    is dropped here as well as at sanitation, so a leftover filler cannot
    become an edge. Pure time tags are dropped for the same reason.
    """
    tags: set[str] = set()
    for domain in LINKING_DOMAINS:
        values = frame.get(domain) or []
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for value in values:
            if value is None:
                continue
            text = str(value).strip()
            if text and not is_closed_vocabulary(text) and not is_temporal_tag(text):
                tags.add(text)
    return tags


def pairs_from_shared_tags(
    rows: list[tuple[int, set[str]]],
) -> list[tuple[int, int]]:
    """Undirected pairs that share a tag, including a whole-word span.

    Lower id first. Stopword-only tags and closed vocabulary do not pair.
    """
    prepared: list[tuple[int, list[tuple[str, ...]]]] = []
    for action_id, tags in rows:
        norms = _usable_norms(tags)
        if norms:
            prepared.append((int(action_id), norms))
    found: set[tuple[int, int]] = set()
    for index, (left_id, left_norms) in enumerate(prepared):
        for right_id, right_norms in prepared[index + 1 :]:
            if left_id == right_id:
                continue
            if any(_norms_share(a, b) for a in left_norms for b in right_norms):
                pair = (
                    (left_id, right_id) if left_id < right_id else (right_id, left_id)
                )
                found.add(pair)
    return sorted(found)
