"""Recursive document decomposition — one level per call (ADR-009, LIT-042).

``decompose_step`` is the pure policy layer the inbox worker invokes for each
``kind='document'`` row. Given a node's content and its parent's context (a
reference frame plus a one-sentence prose gist), it returns the node's own
reference frame, the immediate child texts to enqueue for further
decomposition, a canonical self-contained ``text`` rendering of the node, and
the node's own ``gist`` to thread to its children. An empty child list means
the node is atomic (a leaf memory).

The expensive part — generating the reference frame, deciding the split, and
the canonical rewrite — is delegated to an injected ``splitter`` (LLM-backed in
production, a fake in tests). This module owns only the recursion *policy*:
short-circuit empty content, and guarantee termination via a hard ``max_depth``
cap regardless of what the splitter proposes. The rewrite is unconditional, so
a depth-capped node still carries its canonical ``text`` (LIT-042) — the
densest leaves get the same treatment as naturally atomic ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..reference_frame.schemas import ReferenceFrame

DEFAULT_MAX_DEPTH = 4


@dataclass
class SplitResult:
    """One splitter call's output for a single node.

    ``children`` empty means the splitter judged the content atomic. ``text``
    is the canonical self-contained rendering of the node (third-person,
    subject-bearing, pronouns/abbreviations resolved against the parent
    context) — ``None`` when the model omitted or failed it, in which case
    persistence falls back to the raw content. ``gist`` is a one-sentence
    prose summary threaded to the node's children as their parent context.
    """

    reference_frame: ReferenceFrame
    children: list[str]
    text: str | None = None
    gist: str | None = None


class Splitter(Protocol):
    """Generates a node's reference frame, children, canonical text and gist.

    ``parent_rf`` and ``parent_gist`` are threaded through so children are
    generated with their parent's context (the whole point of hierarchical
    decomposition) — the prose gist is what gives the canonical rewrite a real
    antecedent to resolve subjects against; the RF alone is a lossy entity
    list (LIT-042).
    """

    async def __call__(
        self,
        content: str,
        parent_rf: ReferenceFrame | None,
        parent_gist: str | None,
    ) -> SplitResult: ...


@dataclass
class StepResult:
    """Outcome of decomposing one node.

    ``children`` are the raw texts to enqueue as further ``kind='document'``
    work items; empty means this node is an atomic leaf memory. For leaves the
    worker persists ``text`` (falling back to the raw content when ``None``);
    for internal nodes it threads ``gist`` + the reference frame to the
    children as their parent context.
    """

    reference_frame: ReferenceFrame
    children: list[str]
    text: str | None = None
    gist: str | None = None

    @property
    def is_atomic(self) -> bool:
        return not self.children


async def decompose_step(
    content: str,
    *,
    splitter: Splitter,
    parent_rf: ReferenceFrame | None = None,
    parent_gist: str | None = None,
    depth: int = 0,
    max_depth: int = DEFAULT_MAX_DEPTH,
) -> StepResult:
    """Decompose ``content`` one level. See module docstring."""
    if not content or not content.strip():
        # Nothing to decompose or embed — a trivial atomic node, no LLM call.
        return StepResult(reference_frame=ReferenceFrame(), children=[])

    split = await splitter(content, parent_rf, parent_gist)

    # Hard termination guard: at the depth cap we keep the node's reference
    # frame *and canonical text* but refuse to split further, no matter what
    # the splitter proposed.
    children = list(split.children)
    if depth >= max_depth:
        children = []

    return StepResult(
        reference_frame=split.reference_frame,
        children=children,
        text=split.text,
        gist=split.gist,
    )
