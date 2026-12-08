"""Deterministic fragment heuristics (LIT-042) — unit tests.

``looks_fragmentary`` is the code-level guard, independent of the LLM, that
flags fragment-shaped document leaves ("Library Tools", trailing-comma clauses)
at persist time. Table-driven: each case documents one heuristic.
"""

from __future__ import annotations

import pytest

from pesto_core.document.fragments import looks_fragmentary


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        # orphaned noun phrase, under the minimum length
        "Library Tools",
        # lowercase participle lead + trailing comma
        "using catalogs, indexes, labels, and shelf maps,",
        # trailing comma
        "concentration in Library and Information Studies,",
        # lowercase conjunction lead
        "and reduced processing time by 20 percent.",
        # lowercase preposition lead
        "with a concentration in Library and Information Studies.",
        # no terminal punctuation
        "Alex Example reduced data retrieval time by 20 percent",
        # non-terminal punctuation
        "Alex Example led the migration;",
    ],
)
def test_fragment_shaped_text_is_flagged(text):
    assert looks_fragmentary(text)


@pytest.mark.parametrize(
    "text",
    [
        "Alex Example led the migration to Library Tools.",
        "The resume states a B.A. in Literature with a history concentration.",
        "Alex Example is an Library Engineer specializing in catalog systems!",
        'The report concludes: "retrieval latency dropped by twenty percent."',
        "Did the migration reduce processing time?",
    ],
)
def test_self_contained_sentences_pass(text):
    assert not looks_fragmentary(text)
