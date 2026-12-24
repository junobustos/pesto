"""Whether a stored sentence is a fact, a joke, small talk, or hearsay.

Chitchat, sarcasm, and rumors are kept as memories so they can be found
when someone asks about them. They are not facts: they do not answer a
factual question, they do not link to a factual note as if they asserted
the same claim, and they do not retire a fact during supersession.
"""

from __future__ import annotations

import re

_CHITCHAT = re.compile(
    r"\b(?:haha+|hehe+|lol|lmao|rofl)\b",
    re.IGNORECASE,
)
_SARCASM = re.compile(
    r"(?:\boh sure\b|\byeah right\b|\bas if\b|\bsaid no one\b|"
    r"\bsure[, ]+the\b.+\bdefinitely\b|/s\b)",
    re.IGNORECASE,
)
_HEARSAY = re.compile(
    r"\b(?:rumou?r|reportedly|allegedly|hearsay|gossip|"
    r"heard that|someone said|people say)\b",
    re.IGNORECASE,
)
_ASKS_HEARSAY = re.compile(
    r"\b(?:rumou?r|rumour|reportedly|allegedly|hearsay|"
    r"who (?:said|reported|heard)|heard)\b",
    re.IGNORECASE,
)
_ASKS_JOKE = re.compile(
    r"\b(?:joke|joked|sarcas\w*|kidding|laugh|haha|small talk|chitchat)\b",
    re.IGNORECASE,
)
_FACTUAL_ASK = re.compile(
    r"^\s*(?:when|what|where|who|whom|whose|which|why|how|is|are|does|do|did)\b",
    re.IGNORECASE,
)


def is_chitchat(text: str) -> bool:
    return bool(text and _CHITCHAT.search(text))


def is_sarcasm(text: str) -> bool:
    return bool(text and _SARCASM.search(text))


def is_hearsay(text: str, provenance: dict | None = None) -> bool:
    if text and _HEARSAY.search(text):
        return True
    if not provenance:
        return False
    source = str(provenance.get("source_type") or "").casefold()
    confidence = provenance.get("confidence")
    return (
        source == "told" and isinstance(confidence, (int, float)) and confidence < 0.5
    )


def is_nonfactual(text: str, provenance: dict | None = None) -> bool:
    """True for small talk, sarcasm, or hearsay."""
    return is_chitchat(text) or is_sarcasm(text) or is_hearsay(text, provenance)


def query_asks_about_hearsay(query: str) -> bool:
    return bool(query and _ASKS_HEARSAY.search(query))


def query_asks_about_joke(query: str) -> bool:
    return bool(query and _ASKS_JOKE.search(query))


def query_is_factual(query: str) -> bool:
    return bool(query and _FACTUAL_ASK.search(query.strip()))


def memory_answers_query(
    memory_text: str,
    query_text: str | None,
    provenance: dict | None = None,
) -> bool:
    """False when a non-fact would be returned as the answer to a fact question."""
    if not query_text:
        return True
    if is_hearsay(memory_text, provenance) and not query_asks_about_hearsay(query_text):
        return False
    if (is_chitchat(memory_text) or is_sarcasm(memory_text)) and (
        query_is_factual(query_text) and not query_asks_about_joke(query_text)
    ):
        return False
    return True


def inferred_provenance(text: str) -> dict | None:
    """A write-time claim for a sentence that is not an observed fact.

    Caller-supplied provenance is left untouched by the persist path; this
    only fills a missing claim.
    """
    if is_hearsay(text):
        return {
            "v": 1,
            "source_type": "told",
            "source_id": None,
            "confidence": 0.2,
            "evidence_count": None,
            "verified": False,
        }
    if is_chitchat(text) or is_sarcasm(text):
        return {
            "v": 1,
            "source_type": "inferred",
            "source_id": None,
            "confidence": 0.2,
            "evidence_count": None,
            "verified": False,
        }
    return None


def may_link(
    left_text: str,
    right_text: str,
    left_provenance: dict | None = None,
    right_provenance: dict | None = None,
) -> bool:
    """A fact and a non-fact do not share an edge.

    Linking them lets spreading activation treat the joke or the rumor as
    the fact. Two facts still link, and two non-facts may link to each other.
    """
    left_nf = is_nonfactual(left_text, left_provenance)
    right_nf = is_nonfactual(right_text, right_provenance)
    return left_nf == right_nf
