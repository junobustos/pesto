"""Committed eval results and similar internal artifacts must fail the check."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import check_public_artifacts

ROOT = Path(__file__).resolve().parents[2]
BASELINE_JSON = {
    "date": "2026-12-11",
    "model": "qwen2.5:3b",
    "embedder": "sentence-transformers/all-MiniLM-L6-v2",
    "llm_digest": "synthetic-digest",
    "systems": {
        "pesto": {
            "recall_at_5": 0.7,
            "contamination_at_5": 0.1,
            "meets_standard": False,
        }
    },
}
REPORT_JSON = {
    "date": "2026-12-11",
    "hardware": {"llm_model": "qwen2.5:3b"},
    "systems": {
        "pesto": {
            "metrics": {
                "recall_at_5": 0.7,
                "contamination_at_5": 0.1,
                "meets_standard": False,
            }
        }
    },
    "notes": [],
    "regressions": [],
    "standard": "evals/STANDARD.md",
}
REPORT_MD = """# Memory evaluation 2026-12-11

| System | Recall@5 | Contam@5 |
|---|---|---|
| pesto | 0.700 | 0.100 |
"""
CURATED_TABLE_MD = """# Memory benchmark

| System | Recall@5 | Contamination@5 |
|---|---|---|
| pesto | 0.700 | 0.100 |
"""


@pytest.fixture
def source_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(check_public_artifacts, "ROOT", tmp_path)

    def select(*names):
        monkeypatch.setattr(
            check_public_artifacts.subprocess,
            "check_output",
            Mock(return_value=("\0".join(names) + "\0").encode()),
        )

    return tmp_path, select


def write_file(root: Path, name: str, content: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


@pytest.mark.parametrize(
    "name",
    [
        "evals/baseline.json",
        "evals/reports/2026-12-11.json",
        "evals/reports/2026-12-11.md",
        "assets/icon-contact-sheet.png",
        "assets/pesto-icon.png",
        "desktop/tests/capture_screenshots.mjs",
    ],
)
def test_internal_artifacts_are_rejected(source_snapshot, name, capsys):
    root, select = source_snapshot
    write_file(root, name, "internal-artifact")
    select(name)
    assert check_public_artifacts.main() == 1
    output = capsys.readouterr().out
    assert "FAIL internal artifacts must not be committed" in output
    assert name in output


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("evals/baseline-2026.json", json.dumps(BASELINE_JSON)),
        ("evals/report.json", json.dumps(REPORT_JSON)),
        ("results/eval-report.json", json.dumps(REPORT_JSON)),
        ("notes/baseline-copy.json", json.dumps(BASELINE_JSON)),
        ("evals/report.md", REPORT_MD),
        ("results/eval-report.md", REPORT_MD),
        (
            "docs/memory-eval.md",
            "# Notes\n\n| System | Recall@5 | Contamination@5 |\n|---|---|---|\n",
        ),
    ],
)
def test_renamed_and_relocated_eval_results_are_rejected(
    source_snapshot, name, content, capsys
):
    root, select = source_snapshot
    write_file(root, name, content)
    select(name)
    assert check_public_artifacts.main() == 1
    output = capsys.readouterr().out
    assert "FAIL internal artifacts must not be committed" in output
    assert name in output


def test_cleaned_tree_passes(source_snapshot, capsys):
    root, select = source_snapshot
    write_file(root, "README.md", "# Pesto\n")
    write_file(root, "evals/README.md", "# Memory evaluation\n")
    write_file(root, "evals/BENCHMARK.md", CURATED_TABLE_MD)
    write_file(
        root,
        "evals/cases/stale-launch-date.json",
        json.dumps({"id": "stale-launch-date", "concern": "update"}),
    )
    write_file(root, "tests/fixtures/okf/NOTICE", "fixture\n")
    select(
        "README.md",
        "evals/README.md",
        "evals/BENCHMARK.md",
        "evals/cases/stale-launch-date.json",
        "tests/fixtures/okf/NOTICE",
    )
    assert check_public_artifacts.main() == 0
    assert "no committed eval results" in capsys.readouterr().out


def test_repository_checkout_passes():
    result = subprocess.run(
        [sys.executable, "scripts/check_public_artifacts.py"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
