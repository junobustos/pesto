"""Check Pesto docs navigation, frontmatter, and relative links.

Run from the repository root:

    python scripts/check_docs.py
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAV_PATH = ROOT / "docs" / "nav.json"
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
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


def resolve(base: Path, target: str) -> Path:
    path = (base / target).resolve()
    return path


def load_nav() -> dict:
    return json.loads(NAV_PATH.read_text(encoding="utf-8"))


def nav_pages(nav: dict) -> list[dict]:
    pages: list[dict] = []
    for section in nav.get("sections", []):
        pages.extend(section.get("pages", []))
    return pages


def check() -> list[str]:
    errors: list[str] = []
    if not NAV_PATH.is_file():
        return ["docs/nav.json: missing"]

    try:
        nav = load_nav()
    except json.JSONDecodeError as exc:
        return [f"docs/nav.json: invalid JSON ({exc})"]

    if nav.get("schemaVersion") != 1:
        errors.append("docs/nav.json: schemaVersion must be 1")
    if nav.get("product") != "pesto":
        errors.append("docs/nav.json: product must be pesto")
    if nav.get("basePath") != "/pesto/docs":
        errors.append("docs/nav.json: basePath must be /pesto/docs")
    if not isinstance(nav.get("sections"), list) or not nav["sections"]:
        errors.append("docs/nav.json: sections must be a non-empty list")
        return errors

    pages = nav_pages(nav)
    listed_files = [page.get("file") for page in pages]
    if len(listed_files) != len(set(listed_files)):
        errors.append("docs/nav.json: duplicate file entries")

    slugs = [page.get("slug") for page in pages]
    if len(slugs) != len(set(slugs)):
        errors.append("docs/nav.json: duplicate slugs")

    on_disk = sorted(
        str(path.relative_to(ROOT)) for path in (ROOT / "docs").glob("*.md")
    )
    listed_docs = [path for path in listed_files if path and path.startswith("docs/")]
    for path in on_disk:
        if path not in listed_docs:
            errors.append(f"{path}: not in docs/nav.json")

    required_keys = ("file", "slug", "title", "description")
    for section in nav["sections"]:
        if not section.get("id") or not section.get("title"):
            errors.append("docs/nav.json: each section needs id and title")
        for page in section.get("pages", []):
            missing = [key for key in required_keys if key not in page]
            if missing:
                errors.append(f"docs/nav.json: page missing {', '.join(missing)}")

    for page in pages:
        rel = page.get("file")
        if not rel:
            continue
        src = ROOT / rel
        if not src.is_file():
            errors.append(f"{rel}: listed in nav but missing")
            continue
        text = src.read_text(encoding="utf-8")
        for bad in FORBIDDEN:
            if bad.lower() in text.lower():
                errors.append(f"{rel}: contains {bad!r}")
        if rel.startswith("docs/") and rel.endswith(".md"):
            match = FRONTMATTER.match(text)
            if (
                not match
                or "title:" not in match.group(1)
                or "description:" not in match.group(1)
            ):
                errors.append(f"{rel}: missing title or description frontmatter")
        body = INLINE_CODE.sub("", strip_code(text))
        for target in LINK.findall(body):
            if re.match(r"^[a-z]+:", target):
                continue
            file_part, _, fragment = target.partition("#")
            dest = src if not file_part else resolve(src.parent, file_part)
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
    pages = 0
    if NAV_PATH.is_file():
        try:
            pages = len(nav_pages(load_nav()))
        except json.JSONDecodeError:
            pages = 0
    print(f"{pages} pages checked, {len(errors)} problems")
    return 1 if errors else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    raise SystemExit(main())
