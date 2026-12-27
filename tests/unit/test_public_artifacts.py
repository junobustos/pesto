"""Committed eval results and similar internal artifacts must fail the check."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import check_public_artifacts

ROOT = Path(__file__).resolve().parents[2]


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
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("internal-artifact")
    select(name)
    assert check_public_artifacts.main() == 1
    output = capsys.readouterr().out
    assert "FAIL internal artifacts must not be committed" in output
    assert name in output


def test_cleaned_tree_passes(source_snapshot, capsys):
    _, select = source_snapshot
    select("README.md", "evals/README.md", "evals/BENCHMARK.md")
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
