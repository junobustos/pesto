"""Reject committed eval results and other internal run artifacts.

Run from the repository root. Local ignored files are allowed. Tracked or
force-added copies fail the check. Path rules catch the original artifact
locations. Content rules catch renamed or relocated eval results.
"""

from __future__ import annotations

import argparse
import json
import re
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
ALLOWED_MARKDOWN = {"evals/BENCHMARK.md"}
EVAL_METRIC_KEYS = {"recall_at_5", "meets_standard", "contamination_at_5"}
EVAL_HEADING = re.compile(r"^# Memory evaluation\s+\d{4}-\d{2}-\d{2}\b")
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".json"}


def listed_paths() -> list[str]:
    output = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
    )
    return sorted({path for path in output.decode().split("\0") if path})


def blocked_path(path: str) -> bool:
    if path in BLOCKED_FILES:
        return True
    return any(
        path == prefix[:-1] or path.startswith(prefix) for prefix in BLOCKED_PREFIXES
    )


def _metrics_look_like_eval(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    metrics = payload.get("metrics")
    candidates = [payload]
    if isinstance(metrics, dict):
        candidates.append(metrics)
    return any(EVAL_METRIC_KEYS & candidate.keys() for candidate in candidates)


def looks_like_eval_json(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    if {"systems", "regressions", "standard"} <= data.keys():
        return True
    if "llm_digest" in data and "systems" in data:
        return True
    systems = data.get("systems")
    if isinstance(systems, dict):
        return any(_metrics_look_like_eval(payload) for payload in systems.values())
    return False


def looks_like_eval_text(path: str, text: str) -> bool:
    if path in ALLOWED_MARKDOWN:
        return False
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if EVAL_HEADING.match(first):
        return True
    has_system_table = "| System |" in text
    has_recall = "Recall@5" in text
    has_contamination = "Contamination@5" in text or "Contam@5" in text
    return has_system_table and has_recall and has_contamination


def blocked_content(path: str) -> bool:
    target = ROOT / path
    if not target.is_file() or target.is_symlink():
        return False
    suffix = target.suffix.lower()
    raw = target.read_bytes()
    if suffix == ".json" or raw.lstrip().startswith(b"{"):
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
        if looks_like_eval_json(data):
            return True
    if suffix in TEXT_SUFFIXES or suffix == "":
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return False
        if looks_like_eval_text(path, text):
            return True
    return False


def blocked(path: str) -> bool:
    return blocked_path(path) or blocked_content(path)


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
