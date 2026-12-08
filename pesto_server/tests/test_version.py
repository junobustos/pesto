import tomllib
from pathlib import Path

from pesto_server import version as version_module

ROOT = Path(__file__).resolve().parents[2]


def test_server_version_matches_pyproject():
    expected = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "version"
    ]
    assert version_module.server_version() == expected


def test_server_version_reads_pyproject_when_the_package_is_not_installed(
    monkeypatch,
):
    from importlib.metadata import PackageNotFoundError

    def missing(_name):
        raise PackageNotFoundError

    monkeypatch.setattr(version_module, "version", missing)
    expected = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "version"
    ]
    assert version_module.server_version() == expected
    assert expected == "0.1.0"
