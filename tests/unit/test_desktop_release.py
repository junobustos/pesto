"""Desktop release names and the DMG install window stay documented in source."""

import json
from pathlib import Path

from scripts import check_release

ROOT = Path(__file__).resolve().parents[2]
TAURI = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text())
RELEASE = (ROOT / ".github" / "workflows" / "release-desktop.yml").read_text()
DESKTOP = (ROOT / ".github" / "workflows" / "desktop.yml").read_text()
CLIENT = (ROOT / "scripts" / "install-client.sh").read_text()
GENERATOR = (ROOT / "scripts" / "generate_dmg_background.py").read_text()


def test_tauri_dmg_window_uses_the_pesto_background():
    dmg = TAURI["bundle"]["macOS"]["dmg"]
    assert dmg["background"] == "dmg/background.tiff"
    assert dmg["windowSize"] == {"width": 660, "height": 440}
    assert dmg["appPosition"] == {"x": 180, "y": 198}
    assert dmg["applicationFolderPosition"] == {"x": 480, "y": 198}
    assert (ROOT / "desktop" / "src-tauri" / "dmg" / "background.png").is_file()
    assert (ROOT / "desktop" / "src-tauri" / "dmg" / "background@2x.png").is_file()


def test_dmg_background_keeps_drag_and_open_anyway_guidance():
    assert "Drag to Applications" in GENERATOR
    assert "Open Anyway" in GENERATOR
    assert "Privacy & Security" in GENERATOR
    assert "\u2014" not in GENERATOR
    assert "Open Anyway" in CLIENT
    assert "Privacy & Security" in CLIENT


def test_release_workflow_starts_from_a_version_tag():
    assert "tags:" in RELEASE
    assert '- "v*"' in RELEASE
    assert "workflow_dispatch:" in RELEASE


def test_release_workflow_publishes_stable_download_names():
    for name in (
        "Pesto-macos-apple-silicon.dmg",
        "Pesto-macos-intel.dmg",
        "Pesto-linux-x86_64.AppImage",
        "Pesto-linux-x86_64.deb",
        "Pesto_${version}_aarch64.dmg",
        "Pesto_${version}_x64.dmg",
    ):
        assert name in RELEASE
    assert RELEASE.count("Pesto-macos-apple-silicon.dmg") >= 2
    assert RELEASE.count("Pesto-macos-intel.dmg") >= 2
    assert "TAURI_BUNDLER_DMG_IGNORE_CI" in DESKTOP
    assert "scripts/finalize_dmg_icons.sh" in DESKTOP
    assert "scripts/finalize_dmg_icons.sh" in RELEASE
    assert check_release.check_desktop_download_names() == 0
