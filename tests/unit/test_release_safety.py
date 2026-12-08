"""Publication guards must fail closed without printing secret contents."""

import subprocess
from unittest.mock import Mock

import pytest

from scripts import check_release


@pytest.fixture
def source_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(check_release, "ROOT", tmp_path)

    def select(*names):
        monkeypatch.setattr(
            check_release.subprocess,
            "check_output",
            Mock(return_value=("\0".join(names) + "\0").encode()),
        )

    return tmp_path, select


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.production",
        "local.env",
        "tls.pem",
        "private.key",
        "credentials/token",
        "cloud-credentials.json",
        "service-account.json",
        ".cache/cleanup/source.tar.gz",
        ".pesto/config.json",
        ".venv/bin/python",
        ".codex/settings.json",
        "backups/memory.dump",
        "memory.sql.gz",
        "weights.safetensors",
        "model.gguf",
        "infra.tfstate.backup",
        "infra.tfvars",
        ".pdm-python",
        "runtime.log",
        "__pycache__/x.pyc",
    ],
)
def test_private_paths_rejected_even_if_force_added(source_snapshot, name, capsys):
    root, select = source_snapshot
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("private-test-content-must-not-appear")
    select(name)
    assert check_release.main(paths_only=True) == 1
    output = capsys.readouterr().out
    assert "FAIL prohibited source paths" in output
    assert "private-test-content-must-not-appear" not in output


@pytest.mark.parametrize("target_exists", [True, False])
def test_live_and_broken_symlinks_are_rejected(source_snapshot, target_exists, capsys):
    root, select = source_snapshot
    target = root / "unselected-target"
    if target_exists:
        target.write_text("private-test-content-must-not-appear")
    (root / "README.md").symlink_to(target)
    select("README.md")
    assert check_release.main(paths_only=True) == 1
    assert "private-test-content-must-not-appear" not in capsys.readouterr().out


def test_paths_only_allows_example_and_disclaims_secret_scan(source_snapshot, capsys):
    root, select = source_snapshot
    (root / ".env.example").write_text("# No real credentials\n")
    select(".env.example")
    assert check_release.main(paths_only=True) == 0
    assert "secret scans are still required" in capsys.readouterr().out


def test_missing_scanner_fails_closed(source_snapshot, monkeypatch):
    _, select = source_snapshot
    select()
    monkeypatch.setattr(check_release.shutil, "which", lambda _: None)
    assert check_release.main() == 1


@pytest.mark.parametrize(
    ("returncode", "report"),
    [(2, "private-test-content"), (0, "not-json"), (0, "{}"), (0, '["bad"]')],
)
def test_invalid_scanner_result_is_not_printed(
    source_snapshot, monkeypatch, capsys, returncode, report
):
    _, select = source_snapshot
    select()
    monkeypatch.setattr(check_release.shutil, "which", lambda _: "/test/gitleaks")
    monkeypatch.setattr(
        check_release.subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], returncode, report)),
    )
    assert check_release.main() == 1
    output = capsys.readouterr().out
    assert "FAIL" in output
    assert report not in output


def test_findings_report_only_location_and_rule(source_snapshot, monkeypatch, capsys):
    _, select = source_snapshot
    select()
    monkeypatch.setattr(check_release.shutil, "which", lambda _: "/test/gitleaks")
    report = (
        '[{"File":"example.py","StartLine":2,"RuleID":"test-rule",'
        '"Secret":"private-test-content-must-not-appear"}]'
    )
    monkeypatch.setattr(
        check_release.subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], 1, report)),
    )
    assert check_release.main() == 1
    output = capsys.readouterr().out
    assert "example.py:2 [test-rule]" in output
    assert "private-test-content-must-not-appear" not in output
