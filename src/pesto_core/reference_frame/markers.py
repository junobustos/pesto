"""Subject markers that cluster memories without a speaker node.

Two product clusters are not a shared person, place, or limit:

- Durable facts about the speaker (name, age, hometown, occupation, role)
  share the entity ``identity``. A preference, a feeling, or a fact about
  someone else does not. There is no ``you``, ``me``, or ``self`` tag.
- An occupation and a workplace limit share the entity ``job``. Other
  sentences the model filed as work do not: a job offer is not the role
  someone holds, and a project note already meets related notes through
  the names they share. Personal and social do not get the marker.
  ``job`` is exact-only in the linker, so it does not swallow a longer
  tag such as ``job offer``.

Feeling and time stay out of both clusters. The markers are ordinary entity
strings so the map can draw the edge; dream supersession ignores them, so a
name does not retire an occupation and a workplace limit does not retire a
role.
"""

from __future__ import annotations

import re

IDENTITY_TAG = "identity"
WORK_TOPIC_TAG = "job"
EXACT_ONLY_TAGS = frozenset({IDENTITY_TAG, WORK_TOPIC_TAG})

_FIELDS = frozenset({"work", "personal", "social"})

# Whole-value speaker hubs. A longer phrase that merely contains one of
# these words is a real tag and stays.
_SPEAKER_HUBS = frozenset(
    {
        "self",
        "myself",
        "me",
        "you",
        "i",
        "speaker",
        "the speaker",
        "user",
        "the user",
    }
)

# First token of "I am a …" that is a mood or a hedge, not a role.
_NOT_A_ROLE = frozenset(
    {
        "fan",
        "lover",
        "person",
        "people",
        "big",
        "huge",
        "really",
        "very",
        "so",
        "not",
        "bit",
        "little",
        "total",
        "such",
        "just",
        "only",
        "happy",
        "sad",
        "angry",
        "tired",
        "excited",
        "nervous",
        "hungry",
        "glad",
        "upset",
        "fine",
        "okay",
        "ok",
        "good",
        "bad",
        "sick",
        "anxious",
        "proud",
        "grateful",
        "lonely",
        "bored",
        "afraid",
        "scared",
        "worried",
        "stressed",
        "hopeful",
        "content",
        "sorry",
        "ready",
        "done",
        "sure",
        "able",
        "going",
        "trying",
        "about",
    }
)

# Capitalized words that are not a person's name at the start of a sentence.
_NOT_A_NAME = frozenset(
    {
        "a",
        "an",
        "the",
        "there",
        "this",
        "that",
        "it",
        "what",
        "when",
        "where",
        "why",
        "how",
        "today",
        "yesterday",
        "tomorrow",
        "i",
        "my",
        "our",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    }
)

_NAME = re.compile(
    r"\b(?:my name is|i am called|i'm called|im called)\b",
    re.IGNORECASE,
)
_AGE = re.compile(
    r"\b(?:i am|i'm|im)\s+\d{1,3}\s+years?\s+old\b",
    re.IGNORECASE,
)
_HOMETOWN = re.compile(
    r"\b(?:i am from|i'm from|im from|i grew up in|my hometown is|i was born in)\b",
    re.IGNORECASE,
)
_OCCUPATION = re.compile(
    r"\b(?:(?:i work as|i am employed as|i'm employed as|im employed as|"
    r"my job is|my role is)\s+(?:an?\s+)?|(?:i'm|i am|im)\s+an?\s+)"
    r"(?P<role>[^.?!]+)",
    re.IGNORECASE,
)
_PREFERENCE = re.compile(
    r"\b(?:i love|i like|i hate|i enjoy|i prefer|my favorite|"
    r"i'm fond of|i am fond of|i'm a fan of|i am a fan of|im a fan of)\b",
    re.IGNORECASE,
)
_WORKPLACE = re.compile(
    r"\b(?:at work|at the office|at my office|in the office|"
    r"my workplace|my shift)\b",
    re.IGNORECASE,
)
_RELATION_LEAD = re.compile(
    r"^(?:my|our)\s+(?:girlfriend|boyfriend|husband|wife|partner|brother|"
    r"sister|friend|mother|father|mom|dad|spouse|parent)\b",
    re.IGNORECASE,
)
_PROPER_SUBJECT = re.compile(
    r"^(?P<name>[A-Z][\w'’.-]+)(?:\s+[A-Z][\w'’.-]+)?\s+"
    r"(?:is|was|are|hates?|loves?|likes?|saw|sees|went|goes|has|had|wants?)\b"
)
_FAVORITE_TITLE = re.compile(r"\bis my favorite\b", re.IGNORECASE)
_WORD = re.compile(r"[0-9A-Za-z]+")


def marker_key(value: str) -> str:
    """Casefolded marker spelling, or the folded phrase when it is not one."""
    return " ".join(value.casefold().split()).strip(" .\"'`")


def reserved_marker_conflict(value: str, stored: str) -> bool:
    """True when a snap would merge ``job`` or ``identity`` with other text.

    The two spellings of the marker itself may still snap to each other.
    ``job offer`` must not become ``job``, and ``job`` must not become
    ``job offer``: the marker is an exact cluster key, not a prefix.
    """
    left = marker_key(value)
    right = marker_key(stored)
    if left not in EXACT_ONLY_TAGS and right not in EXACT_ONLY_TAGS:
        return False
    return left != right


def _role_head(role: str) -> str:
    parts = _WORD.findall(role)
    return parts[0].casefold() if parts else ""


def _is_occupation(text: str) -> bool:
    match = _OCCUPATION.search(text)
    if match is None:
        return False
    head = _role_head(match.group("role"))
    if len(head) < 2 or head in _NOT_A_ROLE:
        return False
    return True


def _is_other_person_subject(text: str) -> bool:
    """The sentence is mainly about someone other than the speaker."""
    stripped = text.strip().strip("\"'“”")
    if _PREFERENCE.search(stripped) and not _RELATION_LEAD.match(stripped):
        return False
    if _RELATION_LEAD.match(stripped):
        return True
    match = _PROPER_SUBJECT.match(stripped)
    if match is None:
        return False
    first = match.group("name").casefold().strip(".")
    if first in _NOT_A_NAME:
        return False
    if _FAVORITE_TITLE.search(stripped):
        return False
    return True


def adjust_field(text: str, field: str) -> str:
    """Correct the field when the sentence itself settles it.

    A named person's statement is social. The speaker's occupation is work.
    A name, age, or hometown, and a preference such as a favorite food, stay
    personal even if the model said work. A workplace limit ("at work") is
    work. Anything else keeps the model's field.
    """
    current = (field or "").strip().casefold()
    if current not in _FIELDS:
        current = ""
    if not text or not text.strip():
        return current
    if _is_other_person_subject(text):
        return "social"
    if _is_occupation(text):
        return "work"
    if _NAME.search(text) or _AGE.search(text) or _HOMETOWN.search(text):
        return "personal"
    if _PREFERENCE.search(text):
        return "personal"
    if _WORKPLACE.search(text):
        return "work"
    return current


def is_occupation_statement(text: str) -> bool:
    """True when the sentence states the speaker's occupation or role."""
    return bool(text and text.strip() and _is_occupation(text))


def is_age_statement(text: str) -> bool:
    """True when the sentence states the speaker's age."""
    return bool(text and _AGE.search(text))


def is_identity_statement(text: str) -> bool:
    """True for a durable fact about the speaker, not a preference or a mood."""
    if not text or not text.strip():
        return False
    if _is_other_person_subject(text):
        return False
    if _PREFERENCE.search(text) and not _is_occupation(text):
        return False
    return bool(
        _NAME.search(text)
        or _AGE.search(text)
        or _HOMETOWN.search(text)
        or _is_occupation(text)
    )


def _as_list(values: object) -> list[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    kept: list[str] = []
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text and text not in kept:
            kept.append(text)
    return kept


def _without_markers(values: object) -> list[str]:
    """Drop speaker hubs and reserved markers so the annotator owns them."""
    kept: list[str] = []
    for text in _as_list(values):
        folded = marker_key(text)
        if folded in _SPEAKER_HUBS or folded in EXACT_ONLY_TAGS:
            continue
        kept.append(text)
    return kept


def annotate_frame(text: str, frame: dict | None) -> dict:
    """Add ``identity`` and ``job`` and correct ``field``. Other slots stay.

    Markers the model invented are removed first, then added only when the
    sentence qualifies, so a preference cannot join the identity cluster by
    echoing the few-shot tag.
    """
    source = dict(frame or {})
    field = adjust_field(text or "", str(source.get("field") or ""))
    entities = _without_markers(source.get("entities"))
    if is_identity_statement(text or ""):
        entities.append(IDENTITY_TAG)
    # Occupation and a workplace limit share the work cluster. A work-field
    # label alone is not enough: a job offer is not the role someone holds.
    if is_occupation_statement(text or "") or _WORKPLACE.search(text or ""):
        entities.append(WORK_TOPIC_TAG)
    deduped: list[str] = []
    for value in entities:
        if value not in deduped:
            deduped.append(value)
    return {
        "goals": _without_markers(source.get("goals")),
        "entities": deduped,
        "emotional_valence": _as_list(source.get("emotional_valence")),
        "temporal_scope": _as_list(source.get("temporal_scope")),
        "constraints": _without_markers(source.get("constraints")),
        "field": field,
    }
