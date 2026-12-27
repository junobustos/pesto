"""Reject committed eval results and other internal run artifacts.

Run from the repository root. Local ignored files are allowed. Tracked or
force-added copies fail the check.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOCKED_FILES = {
    "evals/baseline.json",
    "assets/icon-contact-sheet.png",
    "assets/pesto-icon.png",
    "desktop/tests/capture_screenshots.mjs",
}
BLOCKED_PREFIXES = (
    "evals/reports/",
    "evals/longitudinal/",
)


def listed_paths() -> list[str]:
    output = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
    )
    return sorted({path for path in output.decode().split("\0") if path})


def blocked(path: str) -> bool:
    if path in BLOCKED_FILES:
        return True
    return any(
        path == prefix[:-1] or path.startswith(prefix) for prefix in BLOCKED_PREFIXES
    )


def main() -> int:
    bad = [path for path in listed_paths() if blocked(path)]
    if bad:
        print("FAIL internal artifacts must not be committed:")
        for path in bad:
            print(path)
        return 1
    print("Checked repository paths; no committed eval results or internal artifacts")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    raise SystemExit(main())
