"""Public docs stay short, linked, and free of install fallback boilerplate."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text()
PUBLIC_DOCS = [
    ROOT / "README.md",
    ROOT / "CHANGELOG.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "docs" / "architecture.md",
    ROOT / "docs" / "distribution-compliance.md",
    ROOT / "evals" / "BENCHMARK.md",
    ROOT / "examples" / "README.md",
    ROOT / "examples" / "quickstart-demo" / "README.md",
]


def test_readme_is_short_and_leads_with_install():
    lines = README.splitlines()
    assert 40 <= len(lines) <= 72
    assert "Pesto is a Litica project." in README
    assert "Local memory for your AI agents, by" in README
    assert "include_prereleases" not in README
    assert "https://github.com/junobustos/pesto/releases/latest" in README
    assert "releases/latest/download/install-host.sh" in README
    assert "releases/latest/download/install-host.ps1" in README
    assert "curl -fsSL" in README
    assert "https://litica.org/pesto/docs" in README
    assert "https://litica.org/pesto/docs/install" in README
    assert "https://litica.org/pesto/docs/quickstart" in README
    assert "docs/architecture.md" in README
    assert "CONTRIBUTING.md" in README
    assert "CHANGELOG.md" in README
    assert "https://github.com/junobustos/pesto/discussions" in README
    assert "litica.org" in README
    assert "v0.1.0" not in README
    assert "docs/quickstart.md" not in README
    assert "docs/install.md" not in README
    assert "docs/nav.json" not in README
    assert "ROADMAP.md" not in README
    assert "\u2014" not in README


def test_public_docs_avoid_internal_demo_framing():
    forbidden = (
        "Houston",
        "meetup-demo",
        "fictional",
        "presenter",
        "ROADMAP.md",
        "never forgets",
        "non-profit",
    )
    for path in PUBLIC_DOCS:
        text = path.read_text()
        for term in forbidden:
            assert term not in text, f"{path} contains {term}"
        assert "\u2014" not in text, f"{path} contains an em dash"
    assert not (ROOT / "ROADMAP.md").exists()
    assert not (ROOT / "QUICKSTART.md").exists()
    assert not (ROOT / "docs" / "quickstart.md").exists()
    assert not (ROOT / "docs" / "nav.json").exists()
    assert not (ROOT / "docs" / "benchmark.md").exists()
    assert (ROOT / "docs" / "architecture.md").is_file()
    assert (ROOT / "docs" / "distribution-compliance.md").is_file()
    assert (ROOT / "evals" / "BENCHMARK.md").is_file()
