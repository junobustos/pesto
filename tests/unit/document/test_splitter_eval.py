"""Golden-document eval for the real LLM splitter (LIT-042) — opt-in.

Runs the *real* configured LLM splitter over a resume-like telegraphic fixture
(the exact text shape that produced fragment memories) and asserts every
persisted-shape leaf passes the deterministic fragment guard. This is the
behavioural check the prompt-string unit tests cannot give; it costs a handful
of LLM calls, so it runs only when PESTO_RUN_LLM_EVALS=1 is explicitly set.
The default provider is local; hosted providers must be selected explicitly.
"""

from __future__ import annotations

import os

import pytest

from pesto_core.document.decompose import decompose_step
from pesto_core.document.fragments import looks_fragmentary
from pesto_core.reference_frame.schemas import ReferenceFrame

pytestmark = pytest.mark.skipif(
    os.environ.get("PESTO_RUN_LLM_EVALS") != "1", reason="live LLM eval not opted in"
)

MAX_DEPTH = 3

# Fictional resume with telegraphic, subjectless bullets.
RESUME_FIXTURE = """\
Alex Example — Library Systems Developer

- Built a community library catalog using indexes, shelf maps, and labels,
combining twelve donated collections into one searchable inventory
- Led migration to a new catalog, reducing book lookup time by twenty percent
- B.A. in Literature, concentration in history and archival studies
"""


async def _collect_leaves(
    content: str,
    parent_rf: ReferenceFrame | None,
    parent_gist: str | None,
    depth: int,
    leaves: list[str],
) -> None:
    from pesto_core.document.splitter import llm_split

    result = await decompose_step(
        content,
        splitter=llm_split,
        parent_rf=parent_rf,
        parent_gist=parent_gist,
        depth=depth,
        max_depth=MAX_DEPTH,
    )
    if result.is_atomic:
        leaves.append((result.text or content).strip())
        return
    for child in result.children:
        await _collect_leaves(
            child, result.reference_frame, result.gist, depth + 1, leaves
        )


async def test_resume_fixture_yields_no_fragment_leaves():
    leaves: list[str] = []
    await _collect_leaves(RESUME_FIXTURE, None, None, 0, leaves)

    assert leaves, "decomposition produced no leaves"
    fragments = [leaf for leaf in leaves if looks_fragmentary(leaf)]
    assert not fragments, f"fragment-shaped leaves survived: {fragments!r}"
