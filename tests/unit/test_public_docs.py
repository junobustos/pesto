"""Public docs stay short, linked, and free of install fallback boilerplate."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text()
PUBLIC_DOCS = [
    ROOT / "README.md",
    ROOT / "CHANGELOG.md",
    ROOT / "docs" / "quickstart.md",
    ROOT / "docs" / "architecture.md",
    ROOT / "docs" / "cli-and-mcp.md",
    ROOT / "docs" / "self-hosting.md",
    ROOT / "examples" / "README.md",
    ROOT / "examples" / "quickstart-demo" / "README.md",
]


def test_readme_is_short_and_leads_with_install():
    lines = README.splitlines()
    assert 65 <= len(lines) <= 95
    assert "Local memory for your AI agents, by" in README
    assert "include_prereleases" not in README
    assert "https://github.com/junobustos/pesto/releases/latest" in README
    assert "releases/latest/download/install-host.sh" in README
    assert "releases/latest/download/install-host.ps1" in README
    assert "curl -fsSL" in README
    assert "docker compose up --build -d" in README
    assert "if docker compose pull" not in README
    assert "The published image is not available" not in README
    assert "v0.1.0" not in README
    assert "docs/architecture.md" in README
    assert "CONTRIBUTING.md" in README
    assert "CHANGELOG.md" in README
    assert "litica.org" in README
    assert "ROADMAP.md" not in README


def test_public_docs_avoid_internal_demo_framing():
    forbidden = ("Houston", "meetup-demo", "fictional", "presenter", "ROADMAP.md")
    for path in PUBLIC_DOCS:
        text = path.read_text()
        for term in forbidden:
            assert term not in text, f"{path} contains {term}"
    assert not (ROOT / "ROADMAP.md").exists()
    assert not (ROOT / "QUICKSTART.md").exists()
    assert (ROOT / "docs" / "quickstart.md").is_file()
