"""Check remaining repository docs for relative links and public-copy rules.

User documentation lives at https://litica.org/pesto/docs. This repository
keeps contributor and compliance pages only.

Run from the repository root:

    python scripts/check_docs.py
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC_PATHS = (
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "docs/architecture.md",
    "docs/distribution-compliance.md",
    "evals/BENCHMARK.md",
    "evals/README.md",
    "examples/README.md",
    "examples/quickstart-demo/README.md",
    "pesto_server/playground/README.md",
)
REMOVED_DOC_PAGES = (
    "docs/README.md",
    "docs/quickstart.md",
    "docs/install.md",
    "docs/desktop-app.md",
    "docs/connect-agents.md",
    "docs/cli-and-mcp.md",
    "docs/http-api.md",
    "docs/configuration.md",
    "docs/spaces.md",
    "docs/receipts-and-undo.md",
    "docs/dreaming.md",
    "docs/topics.md",
    "docs/wiki-import.md",
    "docs/self-hosting.md",
    "docs/troubleshooting.md",
    "docs/releases.md",
    "docs/benchmark.md",
    "docs/nav.json",
)
HEADING = re.compile(r"^#{1,6} (.+)$", re.M)
LINK = re.compile(r"\]\(([^)\s]+)\)")
CODE_FENCE = re.compile(r"^```.*?^```", re.S | re.M)
INLINE_CODE = re.compile(r"`+[^`\n]*`+")
FORBIDDEN = ("\u2014", "never forgets", "non-profit", "hosted MCP")


def strip_code(text: str) -> str:
    return CODE_FENCE.sub("", text)


def slugify(heading: str) -> str:
    heading = re.sub(r"[`*_]", "", heading).strip().lower()
    heading = re.sub(r"[^\w\- ]", "", heading)
    return heading.replace(" ", "-")


def anchors(path: Path) -> set[str]:
    text = strip_code(path.read_text(encoding="utf-8"))
    return {slugify(match) for match in HEADING.findall(text)}


def check() -> list[str]:
    errors: list[str] = []
    for removed in REMOVED_DOC_PAGES:
        if (ROOT / removed).exists():
            errors.append(f"{removed}: user documentation belongs on litica.org")

    docs_dir = ROOT / "docs"
    if docs_dir.is_dir():
        for path in sorted(docs_dir.glob("*")):
            rel = str(path.relative_to(ROOT))
            if rel not in {"docs/architecture.md", "docs/distribution-compliance.md"}:
                errors.append(f"{rel}: unexpected file in docs/")

    for rel in DOC_PATHS:
        src = ROOT / rel
        if not src.is_file():
            errors.append(f"{rel}: missing")
            continue
        text = src.read_text(encoding="utf-8")
        for bad in FORBIDDEN:
            if bad.lower() in text.lower():
                errors.append(f"{rel}: contains {bad!r}")
        body = INLINE_CODE.sub("", strip_code(text))
        for target in LINK.findall(body):
            if re.match(r"^[a-z]+:", target):
                continue
            file_part, _, fragment = target.partition("#")
            dest = src if not file_part else (src.parent / file_part).resolve()
            try:
                dest.relative_to(ROOT)
            except ValueError:
                errors.append(f"{rel}: link escapes the repository: {target}")
                continue
            if not dest.exists():
                errors.append(f"{rel}: broken link {target}")
            elif fragment and dest.suffix == ".md" and fragment not in anchors(dest):
                errors.append(f"{rel}: missing anchor {target}")
    return errors


def main() -> int:
    errors = check()
    for error in errors:
        print(error)
    print(f"{len(DOC_PATHS)} pages checked, {len(errors)} problems")
    return 1 if errors else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    raise SystemExit(main())
