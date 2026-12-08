"""parse_synthetic_queries robustness.

The synthetic queries feed the replay gate — the sole protection before
demotion for history-less clusters. With gate_min_pass_ratio=0.5 and 3
queries, ONE garbage line accepted as a "query" can tip a cluster into
wrongful demotion (or wrongful retention), so preamble/formatting noise must
not survive parsing.
"""

from __future__ import annotations

from pesto_core.long_term.consolidation.prompts import parse_synthetic_queries


def test_plain_lines_and_bullets_parsed():
    response = "recruiter outreach\n- phone screen scheduling\n* offer timeline"
    assert parse_synthetic_queries(response, max_queries=3) == [
        "recruiter outreach",
        "phone screen scheduling",
        "offer timeline",
    ]


def test_preamble_header_line_is_not_a_query():
    response = "Here are the queries:\nrecruiter outreach\nphone screen scheduling"
    assert parse_synthetic_queries(response, max_queries=2) == [
        "recruiter outreach",
        "phone screen scheduling",
    ]


def test_numbered_lines_have_numbering_stripped():
    response = "1. recruiter outreach\n2) phone screen scheduling"
    assert parse_synthetic_queries(response, max_queries=3) == [
        "recruiter outreach",
        "phone screen scheduling",
    ]


def test_code_fences_dropped():
    response = "```\nrecruiter outreach\n```"
    assert parse_synthetic_queries(response, max_queries=3) == ["recruiter outreach"]


def test_preamble_does_not_displace_a_real_query_at_the_cap():
    """The [:max_queries] slice must apply AFTER filtering — a counted
    preamble line would silently drop the last real query."""
    response = "QUERIES:\nq one\nq two\nq three"
    assert parse_synthetic_queries(response, max_queries=3) == [
        "q one",
        "q two",
        "q three",
    ]


def test_blank_and_whitespace_lines_dropped():
    assert parse_synthetic_queries("\n  \n\t\nreal query\n") == ["real query"]
