"""Slug rules and errors for namespace topics.

A topic is a stable address inside one namespace. The slug is the address
agents look up (`rover`, `entities/rover`). Validation lives here so HTTP,
MCP, and the store reject the same strings.
"""

from __future__ import annotations

import hashlib
import json
import re

SLUG_MAX = 200
TITLE_MAX = 300
GIST_TEXT_MAX = 100_000
RELATION_TYPES = ("supersedes", "contradicts")

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:[._/-][a-z0-9]+)*$")


class TopicError(Exception):
    """A topic or relation write/read that the caller can correct.

    ``status_code`` is the HTTP status the edge should return. ``gist_revision``
    is set on a compare-and-swap conflict so the caller can retry against the
    revision that actually won.
    """

    def __init__(
        self,
        detail: str,
        *,
        status_code: int = 400,
        gist_revision: int | None = None,
        code: str | None = None,
    ):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.gist_revision = gist_revision
        # Machine-readable reason for a refused gist publish: "conflict",
        # "protected", or "claim_lost". Other errors leave it unset.
        self.code = code


def validate_slug(slug: str) -> str:
    """Return a cleaned slug, or raise TopicError(422)."""
    if not isinstance(slug, str):
        raise TopicError("slug must be a string", status_code=422)
    cleaned = slug.strip()
    if not cleaned or len(cleaned) > SLUG_MAX or _SLUG_RE.fullmatch(cleaned) is None:
        raise TopicError(
            "slug must be 1–200 characters of lowercase letters, digits, "
            "and interior . _ / - separators (for example 'rover' or "
            "'entities/rover')",
            status_code=422,
        )
    return cleaned


def validate_title(title: str | None) -> str | None:
    """Blank titles become NULL. Over-long or non-string titles are 422."""
    if title is None:
        return None
    if not isinstance(title, str):
        raise TopicError("title must be a string", status_code=422)
    cleaned = title.strip()
    if not cleaned:
        return None
    if len(cleaned) > TITLE_MAX:
        raise TopicError(
            f"title must be at most {TITLE_MAX} characters", status_code=422
        )
    return cleaned


def validate_gist_text(text: str) -> str:
    if not isinstance(text, str):
        raise TopicError("gist must be a string", status_code=422)
    cleaned = text.strip()
    if not cleaned:
        raise TopicError("gist text is empty", status_code=422)
    if len(cleaned) > GIST_TEXT_MAX:
        raise TopicError(
            f"gist text must be at most {GIST_TEXT_MAX} characters",
            status_code=422,
        )
    return cleaned


def validate_relation_type(relation_type: str) -> str:
    if relation_type not in RELATION_TYPES:
        raise TopicError(
            "relation_type must be 'supersedes' or 'contradicts'",
            status_code=422,
        )
    return relation_type


def rebuild_fingerprint(
    source_ids: list[int], contradiction_pairs: list[tuple[int, int]]
) -> str:
    """Stable id of the live sources a gist was built from.

    Direction of a contradicts edge does not matter. A later claim with the
    same fingerprint is the same rebuild and must not publish another gist.
    """
    pairs = sorted(tuple(sorted(pair)) for pair in contradiction_pairs)
    payload = json.dumps(
        {"sources": sorted(source_ids), "contradicts": pairs},
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def dream_may_overwrite_gist(
    *,
    gist_revision: int,
    current_gist_id: int | None,
    pinned: bool,
    gist_origin: str | None,
    allow_dream_overwrite: bool,
) -> bool:
    """Whether dream may publish over the gist this topic already has.

    Creating the first gist is not an overwrite. After that, the default is
    to replace only a gist that dream itself published, and only when the
    topic is not pinned. ``allow_dream_overwrite`` opts the topic out of both
    protections. A missing origin is treated as manual.
    """
    if current_gist_id is None or gist_revision <= 0:
        return True
    if allow_dream_overwrite:
        return True
    if pinned:
        return False
    return gist_origin == "dream"
