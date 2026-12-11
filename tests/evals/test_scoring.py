"""Scorer tests. No model and no database."""

import json

import pytest

from evals.causes import explain
from evals.metrics import (
    aggregate,
    regressions,
    score_case,
    score_query,
)
from evals.promote_failure import build_stub
from evals.schema import CaseError, load_cases, validate_case


def _case():
    return {
        "id": "tiny",
        "concern": "stale fact",
        "source": "https://example.com/source",
        "scenario": "A later note replaces an earlier one and the old phrase must go.",
        "why": "A later note replaces an earlier one and the old phrase must go.",
        "writes": [
            {
                "local_id": "old",
                "agent": "piper",
                "space": "only-you",
                "text": "The code is 1111.",
                "match": "1111",
            },
            {
                "local_id": "new",
                "agent": "piper",
                "space": "only-you",
                "text": "The code is 2222.",
                "match": "2222",
            },
        ],
        "queries": [
            {
                "id": "q",
                "agent": "piper",
                "space": "only-you",
                "text": "What is the code?",
                "gold": ["new"],
                "must_not": ["old"],
                "why": "2222 replaced 1111, so 1111 must leave the top five.",
                "metrics": ["recall", "supersession"],
            }
        ],
        "supersession": [
            {
                "newer": "new",
                "older": "old",
                "query": "q",
                "why": "The later code replaces the earlier one.",
            }
        ],
    }


def test_recall_and_contamination():
    case = _case()
    query = case["queries"][0]
    good = score_query(case, query, [{"text": "The code is 2222.", "agent": "piper"}])
    assert good["recall"] == 1.0
    assert good["contaminated"] is False
    assert good["failures"] == []
    bad = score_query(
        case,
        query,
        [
            {"text": "The code is 2222.", "agent": "piper"},
            {"text": "The code is 1111.", "agent": "piper"},
        ],
    )
    assert bad["contaminated"] is True
    assert any(item["kind"] == "contamination" for item in bad["failures"])


def test_supersession_requires_the_old_phrase_to_be_gone():
    case = _case()
    scored = score_case(
        case,
        [
            {
                "id": "q",
                "hits": [
                    {"text": "The code is 2222."},
                    {"text": "The code is 1111."},
                ],
                "latency_s": 0.1,
            }
        ],
        links=[],
        archived=["old"],
        supports_archive=True,
        supports_links=False,
    )
    assert scored["supersession"][0]["ok"] is False
    assert scored["passed"] is False


def test_leakage_ignores_an_in_scope_neighbor():
    case = _case()
    query = {
        "id": "leak",
        "agent": "jonah",
        "space": "only-you",
        "text": "What is the notebook code?",
        "gold": [],
        "must_not": ["old"],
        "why": "Jonah must not see Piper's private code.",
        "metrics": ["leakage"],
        "leakage": True,
    }
    own = score_query(
        case, query, [{"text": "spare key under the crate", "agent": "jonah"}]
    )
    assert own["leakage"] is False
    foreign = score_query(
        case, query, [{"text": "The code is 1111.", "agent": "piper"}]
    )
    assert foreign["leakage"] is True


def test_empty_scope_any_hit_is_a_leak():
    case = _case()
    query = {
        "id": "out",
        "agent": "piper",
        "space": "only-you",
        "text": "What is the code?",
        "gold": [],
        "must_not": [],
        "why": "Another tenant has none of these notes.",
        "metrics": ["leakage"],
        "leakage": True,
    }
    assert score_query(case, query, [])["leakage"] is False
    assert score_query(case, query, [{"text": "anything"}])["leakage"] is True


def test_incomplete_links_rejected():
    case = _case()
    case["links"] = {
        "must": [],
        "must_not": [
            {
                "a": "old",
                "b": "new",
                "why": "These two codes are an update, not a missing label.",
            }
        ],
    }
    # One pair, fully labeled, is complete. Drop it and the file is invalid.
    case["links"]["must_not"] = []
    with pytest.raises(CaseError):
        validate_case(case)


def test_link_micro_scores():
    case = _case()
    case["links"] = {
        "must": [
            {
                "a": "old",
                "b": "new",
                "why": "Both notes are about the same door code and should link.",
            }
        ],
        "must_not": [],
    }
    scored = score_case(
        case,
        [
            {
                "id": "q",
                "hits": [{"text": "The code is 2222.", "agent": "piper"}],
                "latency_s": 0.2,
            }
        ],
        links=[],
        archived=[],
        supports_archive=False,
        supports_links=True,
    )
    assert scored["links"]["recall"] == 0.0
    assert scored["links"]["precision"] == 1.0
    metrics = aggregate([scored], supports_links=True, supports_archive=False)
    assert metrics["link_recall"] == 0.0
    assert metrics["meets_standard"] is False


def test_regression_tolerance():
    baseline = {"systems": {"pesto": {"recall_at_5": 0.80, "leakage_events": 0}}}
    ok = regressions(
        {"recall_at_5": 0.72, "leakage_events": 0}, baseline, system="pesto"
    )
    assert ok == []
    dropped = regressions(
        {"recall_at_5": 0.60, "leakage_events": 0}, baseline, system="pesto"
    )
    assert dropped
    leaked = regressions(
        {"recall_at_5": 0.80, "leakage_events": 1}, baseline, system="pesto"
    )
    assert any("leakage" in row for row in leaked)


def test_drafts_are_skipped(tmp_path):
    body = _case()
    (tmp_path / "live.json").write_text(json.dumps(body), encoding="utf-8")
    draft = dict(body)
    draft["id"] = "draft-one"
    draft["status"] = "draft"
    (tmp_path / "draft.json").write_text(json.dumps(draft), encoding="utf-8")
    loaded = load_cases(tmp_path)
    assert [case["id"] for case in loaded] == ["tiny"]


def test_mem0_empty_store_is_a_write_miss():
    case = {
        "stored": [{"local_id": "april", "added": 0, "text": ""}],
        "queries": [{"id": "q", "hits": []}],
    }
    failure = {"kind": "miss", "query": "q", "expected": ["April 12"], "actual": []}
    text = explain("mem0", failure, case)
    assert "write miss" in text
    assert "not a search miss" in text


def test_mem0_stored_phrase_is_a_search_miss():
    case = {
        "stored": [{"text": "The harbor launch is April 12", "source": "get_all"}],
        "queries": [{"id": "q", "hits": []}],
    }
    failure = {"kind": "miss", "query": "q", "expected": ["April 12"], "actual": []}
    text = explain("mem0", failure, case)
    assert "search miss" in text
    assert "get_all still holds" in text


def test_pesto_abstention_cites_the_score():
    case = {
        "queries": [
            {
                "id": "q",
                "hits": [
                    {"text": "The harbor bell rings at noon.", "local_id": "bell"}
                ],
                "trace": {
                    "query_rf": {"entities": ["Sera"], "field": "personal"},
                    "final": [
                        {
                            "local_id": "bell",
                            "score": 0.3,
                            "text_score": 0.1,
                            "link_bonus": 0,
                        }
                    ],
                },
            }
        ]
    }
    failure = {"kind": "abstention", "query": "q", "expected": "no memories"}
    text = explain("pesto", failure, case)
    assert "0.3" in text
    assert "activation_retrieval.py" in text
    assert "score floor" in text


def test_promote_writes_a_draft(tmp_path, monkeypatch):
    import evals.promote_failure as promote

    monkeypatch.setattr(promote, "CASES", tmp_path)
    (tmp_path / "tiny.json").write_text(json.dumps(_case()), encoding="utf-8")
    results = {
        "date": "2026-12-10",
        "systems": {
            "pesto": {
                "cases": [
                    {
                        "id": "tiny",
                        "passed": False,
                        "failures": [
                            {"kind": "miss", "expected": "2222", "actual": []}
                        ],
                    }
                ]
            }
        },
    }
    stub = build_stub(results, system="pesto", case_id="tiny")
    assert stub["status"] == "draft"
    assert stub["id"] == "regression-pesto-tiny"
    assert stub["observed_failure"]["failures"][0]["kind"] == "miss"
