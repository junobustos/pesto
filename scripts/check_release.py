"""Scan a Git-selected source snapshot without copying ignored local state.

Run from the repository root with gitleaks on PATH. No raw matches are printed.
This is a source check, not a substitute for container-layer or history scans.
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STABLE_DOWNLOAD_NAMES = (
    "Pesto-macos-apple-silicon.dmg",
    "Pesto-macos-intel.dmg",
    "Pesto-linux-x86_64.AppImage",
    "Pesto-linux-x86_64.deb",
)
VERSIONED_DOWNLOAD_NAMES = (
    "Pesto_${version}_aarch64.dmg",
    "Pesto_${version}_x64.dmg",
)
FORBIDDEN = re.compile(
    r"(^|/)(\.env($|\.)|[^/]+\.env$|credentials($|/)|\.secrets/|"
    r"\.agents/|\.codex/|\.claude/|\.pesto/|\.cache/|\.venv/|"
    r"\.pdm-build/|__pypackages__/|__pycache__/|node_modules/|backups/|"
    r"\.pdm-python$|\.DS_Store$)|"
    r"[^/]*(credentials|service[-_]account)[^/]*\.json$|"
    r"\.(pem|key|dump|safetensors|gguf|tfstate|tfvars|pyc|log)(\.|$)|"
    r"\.sql\.gz$",
    re.IGNORECASE,
)


def check_desktop_download_names() -> int:
    workflow_path = ROOT / ".github" / "workflows" / "release-desktop.yml"
    if not workflow_path.exists():
        return 0
    workflow = workflow_path.read_text()
    missing = [
        name
        for name in STABLE_DOWNLOAD_NAMES + VERSIONED_DOWNLOAD_NAMES
        if name not in workflow
    ]
    background_1x = ROOT / "desktop" / "src-tauri" / "dmg" / "background.png"
    background_2x = ROOT / "desktop" / "src-tauri" / "dmg" / "background@2x.png"
    if not background_1x.is_file() or not background_2x.is_file():
        missing.append("desktop/src-tauri/dmg background PNGs")
    if 'tags:' not in workflow or '- "v*"' not in workflow:
        missing.append("release-desktop.yml version tag trigger")
    if missing:
        print("FAIL release download names:")
        for name in missing:
            print(name)
        return 1
    print("Checked stable and versioned desktop download names")
    return 0


def main(*, paths_only: bool = False) -> int:
    paths = (
        subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT,
        )
        .decode()
        .split("\0")
    )
    # Check symlinks before exists(): a broken link must not silently disappear
    # from the snapshot, and a live link must never copy data outside the repo.
    paths = sorted(
        {p for p in paths if p and ((ROOT / p).is_symlink() or (ROOT / p).exists())}
    )
    bad = [p for p in paths if FORBIDDEN.search(p) and p != ".env.example"]
    bad += [p for p in paths if (ROOT / p).is_symlink()]
    if bad:
        print("FAIL prohibited source paths:")
        for path in sorted(set(bad)):
            print(path)
        return 1
    if paths_only:
        print(f"Checked {len(paths)} release source paths; no prohibited paths")
        print("Content and history secret scans are still required.")
        return check_desktop_download_names()
    if not shutil.which("gitleaks"):
        print("FAIL install gitleaks before validating a public release")
        return 1
    # Keep temporary files in the ignored local cache; never copy .git or .env.
    cache = ROOT / ".cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="release-scan-", dir=cache) as temp:
        snapshot = Path(temp)
        for name in paths:
            target = snapshot / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        result = subprocess.run(
            [
                "gitleaks",
                "dir",
                str(snapshot),
                "--redact=100",
                "--no-banner",
                "--no-color",
                "--config",
                str(ROOT / ".gitleaks.toml"),
                "--report-format=json",
                "--report-path=-",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode not in (0, 1):
            print("FAIL secret scanner could not complete (raw output withheld)")
            return 1
        try:
            findings = json.loads(result.stdout)
        except json.JSONDecodeError:
            print("FAIL scanner did not return a valid report")
            return 1
        if not isinstance(findings, list) or any(
            not isinstance(finding, dict) for finding in findings
        ):
            print("FAIL scanner did not return a valid report")
            return 1
        print(f"Scanned {len(paths)} release source files; findings: {len(findings)}")
        for finding in findings:
            name = str(finding.get("File", "")).replace(str(snapshot) + "/", "")
            print(f"{name}:{finding.get('StartLine')} [{finding.get('RuleID')}]")
        if findings or result.returncode:
            return 1
        return check_desktop_download_names()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--paths-only",
        action="store_true",
        help="Check release paths only; does not scan content or history for secrets",
    )
    raise SystemExit(main(paths_only=parser.parse_args().paths_only))
