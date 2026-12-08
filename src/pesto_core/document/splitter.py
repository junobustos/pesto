"""LLM-backed document splitter (ADR-009, LIT-042).

One decomposition step as a single LLM call: given a node's text (and its
parent's reference frame + prose gist as context), decide whether the text is
a single atomic fact or should be split, and return the node's reference
frame, its immediate child segments, a canonical self-contained rendering of
the node (``text``), and a one-sentence ``gist`` to thread to its children.
The recursion *policy* (termination, depth cap) lives in
``decompose.decompose_step``; this module only turns one node into a
``SplitResult`` via the model.

The rewrite is *unconditional* and *faithful*: every node returns a
third-person, subject-bearing rendering that resolves pronouns and
abbreviations against the parent context, but may add no fact not present in
the source text or that context. When the model omits or fails the rewrite,
``text`` is ``None`` and persistence falls back to the raw content — never
worse than the pre-LIT-042 behaviour.

On any failure the split response is discarded and the original content is kept
as one atomic memory, without a rewrite/gist. For structurally invalid responses,
retry only reference-frame extraction on that original content using the existing
structured extractor; if it also fails, keep an empty frame. Never stringify
malformed frame values or child objects into memories.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from loguru import logger

from ..reference_frame.config import is_reference_frame_shape
from ..reference_frame.logic import (
    generate_reference_frame,
    raw_dict_to_reference_frame,
)
from ..reference_frame.parse import parse_json_response
from ..reference_frame.schemas import ReferenceFrame
from .decompose import SplitResult

if TYPE_CHECKING:
    from ..llm.base import LLMClient

DEFAULT_SPLIT_MODEL = "gemini-3-flash-preview"


def build_split_prompt(
    content: str,
    parent_rf: ReferenceFrame | None,
    parent_gist: str | None = None,
) -> str:
    """Prompt the model to decompose one node into a ``SplitResult``."""
    context = ""
    if parent_rf is not None or parent_gist:
        lines = ["\nThis text is a part of a larger document."]
        if parent_gist:
            lines.append(f'The parent section, in one sentence: "{parent_gist}"')
        if parent_rf is not None:
            lines.append(
                "The parent section's reference frame (use it as context so "
                "this node stays coherent with its parent):\n"
                f"{json.dumps(parent_rf.to_dict())}"
            )
        context = "\n".join(lines) + "\n"
    return (
        "You decompose a document into a hierarchy of atomic memories.\n"
        "Given the TEXT below, decide:\n"
        "- If it expresses ONE self-contained fact, event, or accomplishment "
        'about a single subject, it is atomic: set "atomic" true and '
        '"children" to []. Never split a sentence whose clauses only make '
        "sense together — prefer one richer self-contained fact over "
        "fragments.\n"
        "- Otherwise split it into 2-8 child segments, each covering one "
        "coherent part. Every child must stand on its own: name its subject "
        "explicitly — no dangling clauses, no orphaned noun phrases. Set "
        '"atomic" false and list them in "children".\n'
        '- Always return "text": THIS text rendered as one or more complete, '
        "self-contained, third-person sentences — name the subject explicitly "
        "and resolve pronouns and abbreviations using the parent context. "
        "HARD RULE: add no fact that is not in the TEXT or the parent "
        "context; if the subject is not stated and not clear from that "
        "context, keep the original wording rather than guess.\n"
        '- Always return "gist": one sentence summarizing THIS text.\n'
        '- Always return "reference_frame" describing THIS text as a whole '
        "(goals, entities, emotional_valence, temporal_scope, constraints as "
        "string lists; field as one string).\n"
        "Respond with ONLY a JSON object: "
        '{"atomic": bool, "reference_frame": {...}, "children": [str, ...], '
        '"text": str, "gist": str}.'
        f"{context}\nTEXT:\n{content}\n"
    )


def _clean_str(value: object) -> str | None:
    """A non-empty stripped string, else None (non-strings are ignored)."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


async def llm_split(
    content: str,
    parent_rf: ReferenceFrame | None,
    parent_gist: str | None = None,
    *,
    llm_client: "LLMClient | None" = None,
    model: str | None = None,
) -> SplitResult:
    """Decompose one node via the LLM. See module docstring for the contract."""
    prompt = build_split_prompt(content, parent_rf, parent_gist)
    try:
        if llm_client is None:
            from ..llm import create_llm_client

            llm_client = create_llm_client(gemini_model=model or DEFAULT_SPLIT_MODEL)
        if model is not None:
            response = await llm_client.generate(prompt, model=model)
        else:
            response = await llm_client.generate(prompt)
    except Exception:
        logger.warning("LLM document split failed; treating node as atomic")
        return SplitResult(ReferenceFrame(), [])

    try:
        raw = parse_json_response(response)
    except (ValueError, json.JSONDecodeError, TypeError):
        logger.warning("Failed to parse split response as JSON")
        return SplitResult(ReferenceFrame(), [])

    frame_raw = raw.get("reference_frame", {})
    children_raw = raw.get("children", [])
    if (
        not is_reference_frame_shape(frame_raw)
        or not isinstance(raw.get("atomic"), bool)
        or not isinstance(children_raw, list)
        or not all(isinstance(child, str) for child in children_raw)
    ):
        logger.warning("Invalid document split response shape; treating node as atomic")
        reference_frame = await generate_reference_frame(
            content, llm_client=llm_client, model=model
        )
        return SplitResult(reference_frame, [])
    reference_frame = raw_dict_to_reference_frame(frame_raw)
    # A node is only split when the model says non-atomic AND returns children.
    children = [] if raw["atomic"] else [c for c in children_raw if c.strip()]
    return SplitResult(
        reference_frame=reference_frame,
        children=children,
        text=_clean_str(raw.get("text")),
        gist=_clean_str(raw.get("gist")),
    )
