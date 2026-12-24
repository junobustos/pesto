"""Same-subject updates during a dream pass.

NREM only looks at memories that have already gone dormant. An update
("the hiring freeze is still in effect", then "the hiring freeze has been
lifted") is often two fresh notes. This step judges pairs that already
share a linking tag, newest first, and does not consult the dormancy gate.

A positive verdict writes memory_relations supersedes (newer -> older) and
soft-archives the older row so it leaves search and the map. The row stays.
A pinned older note is left live and reported.
"""

from __future__ import annotations

from datetime import UTC, datetime

from ..links import is_temporal_tag, tags_share
from ..stance import is_nonfactual

# Shared strings that are not "the same fact, updated". Pairing on a
# feeling would ask the model about every pleasant memory. "job" and
# "identity" do create action_links (a work cluster, a durable-self
# cluster) but they are not one fact replacing another: a name does not
# supersede an occupation, and a workplace limit does not supersede a role.
GENERIC_SUBJECT_TAGS = frozenset(
    {
        "positive",
        "negative",
        "neutral",
        "past",
        "present",
        "future",
        "work",
        "personal",
        "social",
        "good",
        "bad",
        "none",
        "job",
        "identity",
    }
)


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())


def subject_tags(values: list[str]) -> set[str]:
    """Linking tags that can mean 'same subject'.

    Time words are not a subject. Pairing uses the same overlap as the
    linker, including a whole-word span, so ``soup`` and ``Monday soup``
    can be judged as one menu.
    """
    tags = set()
    for value in values:
        text = _norm(str(value))
        if text and text not in GENERIC_SUBJECT_TAGS and not is_temporal_tag(text):
            tags.add(text)
    return tags


def _tags_overlap(left: set[str], right: set[str]) -> bool:
    return any(tags_share(a, b) for a in left for b in right)


def _when(fact: dict) -> tuple:
    created = fact.get("created_at")
    if not isinstance(created, datetime):
        created = datetime.min.replace(tzinfo=UTC)
    elif created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (created, int(fact["id"]))


def candidate_pairs(facts: list[dict], *, limit: int) -> list[tuple[dict, dict]]:
    """Pairs (newer, older) that share a subject tag, newest newer-note first.

    ``limit`` bounds how many the model is asked this pass. Zero yields none.
    """
    if limit <= 0 or len(facts) < 2:
        return []
    prepared = []
    for fact in facts:
        if is_nonfactual(str(fact.get("text") or ""), fact.get("provenance")):
            continue
        tags = subject_tags(list(fact.get("tags") or []))
        if tags:
            prepared.append((fact, tags))
    pairs: list[tuple[dict, dict]] = []
    seen: set[tuple[int, int]] = set()
    for index, (left, left_tags) in enumerate(prepared):
        for right, right_tags in prepared[index + 1 :]:
            if not _tags_overlap(left_tags, right_tags):
                continue
            if _when(left) >= _when(right):
                newer, older = left, right
            else:
                newer, older = right, left
            key = (int(newer["id"]), int(older["id"]))
            if key in seen or key[0] == key[1]:
                continue
            seen.add(key)
            pairs.append((newer, older))
    pairs.sort(key=lambda item: _when(item[0]), reverse=True)
    return pairs[:limit]
