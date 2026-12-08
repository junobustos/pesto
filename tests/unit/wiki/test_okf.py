"""OKF v0.3 parsing, link extraction, and cross-platform normalization.

No database. The finance fixture is a shortened excerpt of the spec examples.
"""

from __future__ import annotations

import os
import shutil
import unicodedata
from pathlib import Path

import pytest

from pesto_core.wiki.okf import load_bundle
from scripts.import_wiki import main as import_main

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "okf" / "finance"


def _ids(bundle) -> set[str]:
    return {concept.okf_id for concept in bundle.concepts}


def _concept(bundle, okf_id):
    return next(concept for concept in bundle.concepts if concept.okf_id == okf_id)


def _rules(bundle, rule: str) -> list:
    return [item for item in bundle.violations if item.rule == rule]


def test_finance_fixture_concepts_links_and_trust():
    bundle = load_bundle(FIXTURE)
    assert bundle.conformant
    assert bundle.okf_version == "0.3"
    assert _ids(bundle) == {
        "metrics/income-statement",
        "computations/revenue",
        "computations/profit",
        "tables/orders",
        "playbooks/freshness-alert",
    }
    assert "references/skills/run-on-bq" not in _ids(bundle)
    assert "index" not in _ids(bundle)
    assert "log" not in _ids(bundle)

    statement = _concept(bundle, "metrics/income-statement")
    assert statement.trust_tier == "human-reviewed"
    assert statement.status == "stable"
    assert [edge.target for edge in statement.links] == [
        "computations/profit",
        "computations/revenue",
    ]
    assert "Each figure is produced by a sanctioned" in statement.body
    assert statement.frontmatter["generated"]["at"] == "2026-06-20T22:53:05Z"

    assert _concept(bundle, "computations/revenue").trust_tier == "human-reviewed"
    assert _concept(bundle, "computations/profit").trust_tier == "machine-confirmed"
    # generated.by human: does not make the tier human-reviewed.
    assert _concept(bundle, "playbooks/freshness-alert").trust_tier == "unverified"
    orders = _concept(bundle, "tables/orders")
    assert orders.trust_tier == "unverified"
    assert orders.links == ()
    assert _rules(bundle, "wikilink-ignored") == []
    assert len(_rules(bundle, "missing-link")) == 2

    revenue = _concept(bundle, "computations/revenue")
    assert revenue.assets[0][0] == "references/attesters/sql-equality.py"
    assert len(revenue.assets[0][1]) == 64
    assert "SELECT SUM(amount) AS revenue" in revenue.body

    dates = [entry.date for entry in bundle.log_entries]
    assert dates == ["2026-05-22", "2026-05-15"]
    assert bundle.log_entries[0].targets == ("metrics/income-statement",)
    assert bundle.log_entries[1].targets == ()
    assert "Thumbs.db" not in {path for path, _digest in bundle.assets}


def test_code_span_and_fence_are_not_links(tmp_path: Path):
    page = tmp_path / "note.md"
    page.write_text(
        "---\ntype: Note\ntitle: Note\n---\n\n"
        "See [real](other.md) and `[[slug]]` plus `[skipped](skipped.md)`.\n\n"
        "```\n[fenced](fenced.md)\n```\n",
        encoding="utf-8",
    )
    (tmp_path / "other.md").write_text(
        "---\ntype: Note\ntitle: Other\n---\n\nBody.\n", encoding="utf-8"
    )
    bundle = load_bundle(tmp_path)
    note = _concept(bundle, "note")
    assert [edge.target for edge in note.links] == ["other"]
    assert _rules(bundle, "wikilink-ignored") == []
    assert not any(item.rule == "missing-link" for item in bundle.violations)


def test_yes_is_a_string_and_duplicate_keys_fail(tmp_path: Path):
    (tmp_path / "flag.md").write_text(
        "---\ntype: Note\ntitle: yes\n---\n\nKept.\n", encoding="utf-8"
    )
    bundle = load_bundle(tmp_path)
    assert _concept(bundle, "flag").title == "yes"
    assert _concept(bundle, "flag").frontmatter["title"] == "yes"

    (tmp_path / "dup.md").write_text(
        "---\ntype: Note\ntype: Other\n---\n\nNope.\n", encoding="utf-8"
    )
    again = load_bundle(tmp_path)
    assert any(item.rule == "frontmatter-yaml" for item in again.errors())


def test_crlf_and_nfd_filename_match_lf_nfc(tmp_path: Path):
    stem = "caf\u00e9"
    body = "---\ntype: Note\ntitle: Cafe\n---\n\nSee [other](other.md).\n"
    nfc = tmp_path / "nfc"
    nfd = tmp_path / "nfd"
    for root, normalized, newline in (
        (nfc, "NFC", "\n"),
        (nfd, "NFD", "\r\n"),
    ):
        root.mkdir()
        name = unicodedata.normalize(normalized, f"{stem}.md")
        text = body.replace("\n", newline)
        (root / name).write_bytes(text.encode("utf-8"))
        (root / "other.md").write_text(
            "---\ntype: Note\ntitle: Other\n---\n\nThere.\n", encoding="utf-8"
        )
    left = load_bundle(nfc)
    right = load_bundle(nfd)
    assert [concept.slug for concept in left.concepts] == [
        concept.slug for concept in right.concepts
    ]
    assert [concept.okf_id for concept in left.concepts] == [
        concept.okf_id for concept in right.concepts
    ]
    assert [concept.body for concept in left.concepts] == [
        concept.body for concept in right.concepts
    ]
    assert [concept.links for concept in left.concepts] == [
        concept.links for concept in right.concepts
    ]
    assert left.concepts[0].okf_id == "café"


def test_lenient_wikilinks_sources_and_owner_log(tmp_path: Path):
    entities = tmp_path / "entities"
    concepts = tmp_path / "concepts"
    raw = tmp_path / "raw" / "transcripts"
    entities.mkdir(parents=True)
    concepts.mkdir()
    raw.mkdir(parents=True)
    (raw / "example-conversation.txt").write_text(
        "synthetic transcript\n", encoding="utf-8"
    )
    (entities / "rain-gauge.md").write_text(
        "---\n"
        'title: "Rain Gauge"\n'
        "created: 2026-01-02\n"
        "updated: 2026-01-05\n"
        "type: entity\n"
        "tags: [infrastructure, sustainability]\n"
        "sources: [raw/transcripts/example-conversation.txt]\n"
        "---\n\n"
        "# Rain Gauge\n\n"
        "See [[irrigation-plan]] and [[missing-page|alias]] "
        "and [[folder/slug#heading]].\n"
        "Code stays put: `[[wikilinks]]`.\n",
        encoding="utf-8",
    )
    (concepts / "irrigation-plan.md").write_text(
        "---\n"
        'title: "Irrigation Plan"\n'
        "type: concept\n"
        "tags: [sustainability]\n"
        "sources: []\n"
        "---\n\n"
        "# Irrigation Plan\n\n"
        "Feeds [[rain-gauge]].\n",
        encoding="utf-8",
    )
    (tmp_path / "SCHEMA.md").write_text(
        "Use `[[wikilinks]]` in pages.\n", encoding="utf-8"
    )
    (tmp_path / "index.md").write_text(
        "# Wiki Index\n\n## Entities\n\n- [[rain-gauge]] — a gauge\n",
        encoding="utf-8",
    )
    (tmp_path / "log.md").write_text(
        "# Wiki Log\n\n"
        "## [2026-01-06] note | Rain Gauge\n"
        "- Calibration is still open.\n",
        encoding="utf-8",
    )
    (tmp_path / ".DS_Store").write_bytes(b"junk")
    (tmp_path / "Thumbs.db").write_bytes(b"junk")
    (tmp_path / "._hidden").write_bytes(b"junk")
    obsidian = tmp_path / ".obsidian"
    obsidian.mkdir()
    (obsidian / "workspace.json").write_text("{}", encoding="utf-8")

    strict = load_bundle(tmp_path)
    assert any(item.rule == "log-date-heading" for item in strict.errors())
    gauge = _concept(strict, "entities/rain-gauge")
    assert gauge.links == ()
    assert _rules(strict, "wikilink-ignored")
    assert gauge.frontmatter["sources"] == ["raw/transcripts/example-conversation.txt"]
    assert "SCHEMA.md" in strict.skipped_markdown

    lenient = load_bundle(tmp_path, lenient=True)
    assert lenient.conformant
    gauge = _concept(lenient, "entities/rain-gauge")
    assert [edge.target for edge in gauge.links] == ["concepts/irrigation-plan"]
    assert gauge.assets[0][0] == "raw/transcripts/example-conversation.txt"
    assert any(item.rule == "v02-path-fallback" for item in lenient.violations)
    assert lenient.log_entries[0].targets == ("entities/rain-gauge",)
    assert ".DS_Store" in lenient.ignored
    assert "Thumbs.db" in lenient.ignored
    assert ".obsidian" in lenient.ignored
    assert all(".obsidian" not in path for path, _digest in lenient.assets)


def test_reserved_index_log_and_case_collision(tmp_path: Path):
    nested = tmp_path / "group"
    nested.mkdir()
    (nested / "index.md").write_text(
        "---\ntitle: nope\n---\n\n# Group\n", encoding="utf-8"
    )
    (tmp_path / "log.md").write_text(
        "---\ntitle: nope\n---\n\n## 2026-01-01\n* ok\n", encoding="utf-8"
    )
    bundle = load_bundle(tmp_path)
    assert any(item.rule == "index-frontmatter" for item in bundle.errors())
    assert any(item.rule == "log-frontmatter" for item in bundle.errors())

    (tmp_path / "Note.md").write_text(
        "---\ntype: Note\n---\n\nOne.\n", encoding="utf-8"
    )
    (tmp_path / "note.md").write_text(
        "---\ntype: Note\n---\n\nTwo.\n", encoding="utf-8"
    )
    collided = load_bundle(tmp_path)
    assert any(item.rule == "case-collision" for item in collided.errors())


def test_symlink_is_not_followed(tmp_path: Path):
    outside = tmp_path / "outside.md"
    outside.write_text("---\ntype: Note\n---\n\nSecret.\n", encoding="utf-8")
    link = tmp_path / "bundle"
    link.mkdir()
    try:
        os.symlink(outside, link / "secret.md")
    except OSError:
        pytest.skip("symlinks are not available")
    bundle = load_bundle(link)
    assert _ids(bundle) == set()
    assert any(item.rule == "symlink" for item in bundle.violations)


def test_import_cli_requires_a_key_or_local(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    monkeypatch.delenv("PESTO_IMPORT_AUTH", raising=False)
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    assert import_main(["import", str(wiki), "--namespace", "unused"]) == 2
    assert (
        import_main(
            [
                "import",
                str(wiki),
                "--local",
                "--namespace",
                "unused",
            ]
        )
        == 2
    )


def test_validate_cli_exit_codes(tmp_path: Path):
    wiki = tmp_path / "wiki"
    shutil.copytree(FIXTURE, wiki)
    assert import_main(["validate", str(wiki)]) == 0
    (wiki / "log.md").write_text(
        "# Wiki Log\n\n## [2026-01-01] note | Something\n", encoding="utf-8"
    )
    assert import_main(["validate", str(wiki)]) == 1
    assert import_main(["validate", str(wiki), "--lenient"]) == 0
