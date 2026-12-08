"""Read an Open Knowledge Format v0.3 bundle from a directory.

The normative text is the OKF specification at ``OKF_SPEC_COMMIT``. This
module is the consumer: it finds concepts, resolves links and path fields,
and reports every violation it can see in one pass. It does not write to
Pesto. ``importer.py`` does that.

Cross-platform differences that are not part of the knowledge are removed
before a concept id or a gist is chosen:

- UTF-8 BOM is stripped and CR/LF newlines become LF.
- Filenames are Unicode-normalized to NFC.
- Paths use ``/``.
- ``index.md`` and ``log.md`` match case-insensitively, because a
  case-insensitive volume cannot tell them apart.
- Concept slugs are case-folded so the same page is one topic on every
  machine. The original NFC path is kept as ``okf.id``.

A file that differs only by those rules loads as the same bundle.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import unquote

import yaml

from pesto_core.long_term.topics import GIST_TEXT_MAX, TITLE_MAX, validate_slug

OKF_VERSION = "0.3"
OKF_SPEC_COMMIT = "527e81aff55992be21507e97004286789126f88c"
OKF_SPEC_URL = (
    "https://github.com/open-knowledge-format/open-knowledge-format/blob/"
    f"{OKF_SPEC_COMMIT}/SPEC.md"
)

_RESERVED = frozenset({"index.md", "log.md"})
_OS_JUNK = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})
_TIMESTAMP_KEYS = frozenset(
    {
        "generated.at",
        "verified.at",
        "stale_after",
        "sources.last_modified",
        "usage_window.from",
        "usage_window.to",
    }
)
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_TIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_OWNER_LOG = re.compile(r"^\[(\d{4}-\d{2}-\d{2})\]\s+(.+)$")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_INLINE_LINK = re.compile(
    r"(?<!!)\[([^\]\n]*)\]\(\s*(<[^>\n]+>|[^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(\s*(<[^>\n]+>|[^)\s]+)")
_REF_USE = re.compile(r"(?<!!)\[([^\]\n]+)\]\[([^\]\n]*)\]")
_REF_DEF = re.compile(
    r"^[ ]{0,3}\[([^\]\n]+)\]:[ \t]*(?:<([^>\n]+)>|(\S+))",
    re.MULTILINE,
)
_WIKI = re.compile(r"(?<!!)\[\[([^\]\n|#]+?)(#[^\]\n|]+)?(?:\|([^\]\n]*))?\]\]")
_INDEX_ITEM = re.compile(r"^[ \t]*[-*+][ \t]+(.*)$")
_BOOL_TAG = "tag:yaml.org,2002:bool"
_BOOL_12 = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")


def _yaml_loader() -> type[yaml.SafeLoader]:
    """YAML 1.2 core schema plus native timestamps.

    PyYAML's safe loader is YAML 1.1: it treats ``yes`` and ``on`` as
    booleans. OKF requires the 1.2 core schema, and also native timestamps
    so a quoted date and a YAML date are the same instant.
    """

    class OkfLoader(yaml.SafeLoader):
        pass

    resolvers: dict = {}
    for key, items in yaml.SafeLoader.yaml_implicit_resolvers.items():
        kept = []
        for tag, pattern in items:
            if tag == _BOOL_TAG:
                continue
            kept.append((tag, pattern))
        if kept:
            resolvers[key] = kept
    OkfLoader.yaml_implicit_resolvers = resolvers
    yaml.add_implicit_resolver(_BOOL_TAG, _BOOL_12, list("tTfF"), Loader=OkfLoader)

    def construct_mapping(loader: yaml.SafeLoader, node: yaml.Node, deep: bool = False):
        mapping: dict = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if isinstance(key, list):
                key = tuple(key)
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    OkfLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping
    )
    return OkfLoader


_LOADER = _yaml_loader()


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    severity: str
    message: str

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "line": self.line,
            "rule": self.rule,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass(frozen=True, order=True)
class LinkEdge:
    kind: str
    field: str
    target: str

    def as_dict(self) -> dict:
        item = {"kind": self.kind, "target": self.target}
        if self.field:
            item["field"] = self.field
        return item


@dataclass(frozen=True)
class Concept:
    okf_id: str
    slug: str
    path: str
    title: str
    body: str
    type: str
    frontmatter: dict
    trust_tier: str
    status: str
    links: tuple[LinkEdge, ...]
    missing: tuple[tuple[int, str], ...]
    assets: tuple[tuple[str, str], ...]
    superseded_by: str | None

    def metadata(self, bundle_version: str | None) -> dict:
        """JSON object stored on the gist. Key order is not significant."""
        return {
            "assets": [
                {"path": path, "sha256": digest} for path, digest in self.assets
            ],
            "body_sha256": hashlib.sha256(self.body.encode()).hexdigest(),
            "bundle_okf_version": bundle_version,
            "frontmatter": self.frontmatter,
            "id": self.okf_id,
            "links": [edge.as_dict() for edge in self.links],
            "okf_version": OKF_VERSION,
            "path": self.path,
            "slug": self.slug,
            "spec": OKF_SPEC_COMMIT,
            "status": self.status,
            "title": self.title,
            "trust_tier": self.trust_tier,
            "type": self.type,
        }


@dataclass(frozen=True)
class LogEntry:
    path: str
    line: int
    date: str
    ordinal: int
    text: str
    targets: tuple[str, ...]

    @property
    def source_id(self) -> str:
        digest = hashlib.sha256(self.text.encode()).hexdigest()[:16]
        return f"okf-log:{self.path}:{self.date}:{self.ordinal}:{digest}"

    @property
    def identity_prefix(self) -> str:
        return f"okf-log:{self.path}:{self.date}:{self.ordinal}:"


@dataclass
class Bundle:
    okf_version: str | None
    bundle_meta: dict
    concepts: tuple[Concept, ...]
    log_entries: tuple[LogEntry, ...]
    assets: tuple[tuple[str, str], ...]
    violations: tuple[Violation, ...]
    skipped_markdown: tuple[str, ...]
    ignored: tuple[str, ...]
    lenient: bool
    _fallback: bool = field(default=False, repr=False)

    def errors(self) -> tuple[Violation, ...]:
        return tuple(item for item in self.violations if item.severity == "error")

    @property
    def conformant(self) -> bool:
        return not self.errors()


def load_bundle(root: Path, *, lenient: bool = False) -> Bundle:
    """Read ``root`` and return every concept, asset, and violation.

    ``lenient`` is the compatibility mode for a wiki that is close to OKF
    but still uses Obsidian wikilinks, string ``sources``, or
    ``## [YYYY-MM-DD] action | title`` log headings. It does not relax
    unreadable files, slug collisions, or an empty page: those cannot be
    stored.
    """
    root = root.resolve()
    if not root.is_dir():
        violation = Violation(
            "", 0, "bundle-root", "error", f"{root} is not a directory"
        )
        return Bundle(None, {}, (), (), (), (violation,), (), (), lenient)

    violations: list[Violation] = []
    ignored: list[str] = []
    files: dict[str, Path] = {}
    _collect(root, root, files, ignored, violations)

    texts: dict[str, str] = {}
    for rel in sorted(files):
        if not rel.casefold().endswith(".md"):
            continue
        text, error = _read_markdown(files[rel])
        if error is not None:
            violations.append(Violation(rel, 1, "utf-8", "error", error))
            continue
        assert text is not None
        texts[rel] = text

    case_groups: dict[str, list[str]] = {}
    for rel in files:
        case_groups.setdefault(rel.casefold(), []).append(rel)
    for group in case_groups.values():
        if len(group) > 1:
            listed = ", ".join(sorted(group))
            for rel in sorted(group):
                violations.append(
                    Violation(
                        rel,
                        1,
                        "case-collision",
                        "error",
                        f"these paths differ only by case: {listed}",
                    )
                )

    bundle_version, bundle_meta, index_violations = _bundle_index(texts)
    violations.extend(index_violations)
    fallback = _version_allows_fallback(bundle_version)

    parsed: list[_Parsed] = []
    skipped: list[str] = []
    for rel in sorted(texts):
        name = rel.rsplit("/", 1)[-1]
        if name.casefold() in _RESERVED:
            if rel != "index.md":
                violations.extend(_reserved_file(rel, texts[rel], lenient))
            continue
        concept, notes, skip = _parse_concept(rel, texts[rel])
        violations.extend(notes)
        if concept is None:
            if skip:
                skipped.append(rel)
            continue
        parsed.append(concept)

    by_id = {item.okf_id: item for item in parsed}
    slug_owner: dict[str, str] = {}
    for item in parsed:
        previous = slug_owner.get(item.slug)
        if previous is not None:
            violations.append(
                Violation(
                    item.path,
                    1,
                    "slug-collision",
                    "error",
                    f"slug {item.slug!r} is also used by {previous}",
                )
            )
        else:
            slug_owner[item.slug] = item.okf_id
        if len(item.title) > TITLE_MAX:
            violations.append(
                Violation(
                    item.path,
                    1,
                    "title-too-long",
                    "error",
                    f"title is longer than {TITLE_MAX} characters",
                )
            )
        if not item.body.strip():
            violations.append(
                Violation(item.path, 1, "gist-empty", "error", "concept body is empty")
            )
        elif len(item.body.strip()) > GIST_TEXT_MAX:
            violations.append(
                Violation(
                    item.path,
                    1,
                    "gist-too-long",
                    "error",
                    f"concept body is longer than {GIST_TEXT_MAX} characters",
                )
            )

    file_index = _FileIndex(set(files), {item.okf_id: item.path for item in parsed})
    concepts: list[Concept] = []
    for item in sorted(parsed, key=lambda concept: concept.slug):
        concepts.append(
            _finish_concept(
                item,
                texts[item.path],
                file_index,
                by_id,
                bundle_version,
                fallback,
                lenient,
                violations,
            )
        )

    entries = _logs(texts, concepts, file_index, lenient, fallback, violations)
    assets = tuple(
        (rel, hashlib.sha256(files[rel].read_bytes()).hexdigest())
        for rel in sorted(files)
        if not rel.casefold().endswith(".md")
    )
    concepts = list(_with_asset_hashes(concepts, assets))
    violations.sort(key=lambda item: (item.path, item.line, item.rule, item.message))
    return Bundle(
        okf_version=bundle_version,
        bundle_meta=bundle_meta,
        concepts=tuple(concepts),
        log_entries=tuple(entries),
        assets=assets,
        violations=tuple(violations),
        skipped_markdown=tuple(sorted(skipped)),
        ignored=tuple(sorted(set(ignored))),
        lenient=lenient,
        _fallback=fallback,
    )


@dataclass
class _Parsed:
    okf_id: str
    slug: str
    path: str
    title: str
    body: str
    type: str
    frontmatter: dict
    raw_frontmatter: str
    trust_tier: str
    status: str
    superseded_raw: str | None


class _FileIndex:
    def __init__(self, files: set[str], concept_paths: dict[str, str]) -> None:
        self.files = files
        self.concept_paths = concept_paths
        self.by_fold: dict[str, list[str]] = {}
        for rel in files:
            self.by_fold.setdefault(rel.casefold(), []).append(rel)
        self.id_by_fold = {okf_id.casefold(): okf_id for okf_id in concept_paths}
        stems: dict[str, list[str]] = {}
        for okf_id in concept_paths:
            stem = okf_id.rsplit("/", 1)[-1].casefold()
            stems.setdefault(stem, []).append(okf_id)
        self.stems = stems


def _collect(
    root: Path,
    directory: Path,
    files: dict[str, Path],
    ignored: list[str],
    violations: list[Violation],
) -> None:
    children = sorted(directory.iterdir(), key=lambda path: path.name)
    for child in children:
        name = unicodedata.normalize("NFC", child.name)
        rel = child.relative_to(root).as_posix()
        rel = unicodedata.normalize("NFC", rel)
        if child.is_symlink():
            ignored.append(rel)
            violations.append(
                Violation(
                    rel,
                    1,
                    "symlink",
                    "warning",
                    "symbolic links are not part of the bundle",
                )
            )
            continue
        if name.startswith(".") or name.casefold() in _OS_JUNK or name.startswith("._"):
            ignored.append(rel)
            continue
        if child.is_dir():
            _collect(root, child, files, ignored, violations)
            continue
        if child.is_file():
            if rel in files:
                violations.append(
                    Violation(
                        rel,
                        1,
                        "case-collision",
                        "error",
                        "two paths normalize to the same NFC path",
                    )
                )
                continue
            files[rel] = child


def _read_markdown(path: Path) -> tuple[str | None, str | None]:
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"not UTF-8 ({exc.reason})"
    return text.replace("\r\n", "\n").replace("\r", "\n"), None


def _split_frontmatter(text: str) -> tuple[str | None, str, str | None]:
    """Return ``(yaml, body, error rule)``.

    ``yaml is None`` means the file has no frontmatter. An error rule means
    the file tried to open a frontmatter block and failed.
    """
    if not text.startswith("---"):
        return None, text, None
    first, _, rest = text.partition("\n")
    if first != "---":
        return None, text, "frontmatter-delimiter"
    lines = rest.split("\n")
    for index, line in enumerate(lines):
        if line == "---":
            raw = "\n".join(lines[:index])
            body = "\n".join(lines[index + 1 :])
            return raw, body, None
    return None, text, "frontmatter-unclosed"


def _load_yaml(raw: str, path: str) -> tuple[object, list[Violation]]:
    notes: list[Violation] = []
    try:
        loaded = yaml.load(raw, Loader=_LOADER) if raw.strip() else {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = (mark.line + 2) if mark is not None else 1
        problem = getattr(exc, "problem", None) or str(exc)
        notes.append(Violation(path, line, "frontmatter-yaml", "error", problem))
        return None, notes
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        notes.append(
            Violation(
                path,
                1,
                "frontmatter-mapping",
                "error",
                "frontmatter must be a YAML mapping",
            )
        )
        return None, notes
    return loaded, notes


def _bundle_index(
    texts: dict[str, str],
) -> tuple[str | None, dict, list[Violation]]:
    notes: list[Violation] = []
    text = texts.get("index.md")
    meta: dict = {}
    version: str | None = None
    if text is None:
        return None, meta, notes
    raw, body, error = _split_frontmatter(text)
    if error == "frontmatter-delimiter":
        notes.append(
            Violation(
                "index.md",
                1,
                "frontmatter-delimiter",
                "error",
                "the opening frontmatter line must be exactly ---",
            )
        )
    elif error == "frontmatter-unclosed":
        notes.append(
            Violation(
                "index.md",
                1,
                "frontmatter-unclosed",
                "error",
                "frontmatter never closes",
            )
        )
    elif raw is not None:
        loaded, yaml_notes = _load_yaml(raw, "index.md")
        notes.extend(yaml_notes)
        if isinstance(loaded, dict):
            normalized, time_notes = _normalize_tree(loaded, "index.md", raw)
            notes.extend(time_notes)
            meta = normalized
            if _present(normalized.get("type")):
                notes.append(
                    Violation(
                        "index.md",
                        1,
                        "reserved-type",
                        "warning",
                        "index.md is not a concept, even when it has a type",
                    )
                )
            raw_version = normalized.get("okf_version")
            if raw_version is not None and not isinstance(raw_version, str):
                notes.append(
                    Violation(
                        "index.md",
                        1,
                        "okf-version-type",
                        "warning",
                        "okf_version should be a quoted string",
                    )
                )
            if raw_version is not None:
                version = str(raw_version)
                if version != OKF_VERSION:
                    notes.append(
                        Violation(
                            "index.md",
                            1,
                            "okf-version-unknown",
                            "warning",
                            f"declared okf_version {version} is not {OKF_VERSION}; "
                            "consuming it on a best-effort basis",
                        )
                    )
    entry_text = body if error is None else text
    offset = text[: len(text) - len(entry_text)].count("\n") if error is None else 0
    notes.extend(_index_entries("index.md", entry_text, offset))
    return version, {k: v for k, v in meta.items() if k != "okf_version"}, notes


def _index_entries(path: str, body: str, offset: int = 0) -> list[Violation]:
    notes = []
    for number, line in enumerate(body.split("\n"), start=1 + offset):
        match = _INDEX_ITEM.match(line)
        if match is None:
            continue
        item = match.group(1)
        if "](" not in item and not item.endswith("/)") and "][" not in item:
            notes.append(
                Violation(
                    path,
                    number,
                    "index-entry",
                    "warning",
                    "index entry is not a Markdown link",
                )
            )
    return notes


def _reserved_file(path: str, text: str, lenient: bool) -> list[Violation]:
    notes: list[Violation] = []
    name = path.rsplit("/", 1)[-1].casefold()
    raw, body, error = _split_frontmatter(text)
    if name == "log.md":
        if error is not None or raw is not None:
            notes.append(
                Violation(
                    path,
                    1,
                    "log-frontmatter",
                    "error",
                    "log.md has no frontmatter",
                )
            )
        notes.extend(
            _check_log_headings(
                path, body if raw is not None or error else text, lenient
            )
        )
        return notes
    # index.md
    if path != "index.md" and (raw is not None or error is not None):
        notes.append(
            Violation(
                path,
                1,
                "index-frontmatter",
                "error",
                "an index.md below the bundle root has no frontmatter",
            )
        )
    elif error == "frontmatter-delimiter":
        notes.append(
            Violation(
                path,
                1,
                "frontmatter-delimiter",
                "error",
                "the opening frontmatter line must be exactly ---",
            )
        )
    elif error == "frontmatter-unclosed":
        notes.append(
            Violation(
                path, 1, "frontmatter-unclosed", "error", "frontmatter never closes"
            )
        )
    if path != "index.md":
        notes.extend(_index_entries(path, body if error is None else text))
    if isinstance(raw, str):
        loaded, yaml_notes = _load_yaml(raw, path)
        if path != "index.md":
            notes.extend(yaml_notes)
        elif error is None:
            pass
        if isinstance(loaded, dict) and _present(loaded.get("type")):
            notes.append(
                Violation(
                    path,
                    1,
                    "reserved-type",
                    "warning",
                    "index.md is not a concept, even when it has a type",
                )
            )
    return notes


def _check_log_headings(path: str, text: str, lenient: bool) -> list[Violation]:
    notes = []
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.startswith("## "):
            continue
        heading = line[3:].strip()
        if _DATE.fullmatch(heading):
            continue
        if lenient and _OWNER_LOG.fullmatch(heading):
            continue
        notes.append(
            Violation(
                path,
                number,
                "log-date-heading",
                "error",
                "a log date heading must be ## YYYY-MM-DD",
            )
        )
    return notes


def _parse_concept(
    path: str, text: str
) -> tuple[_Parsed | None, list[Violation], bool]:
    notes: list[Violation] = []
    raw, body, error = _split_frontmatter(text)
    if error == "frontmatter-delimiter":
        notes.append(
            Violation(
                path,
                1,
                "frontmatter-delimiter",
                "error",
                "the opening frontmatter line must be exactly ---",
            )
        )
        return None, notes, False
    if error == "frontmatter-unclosed":
        notes.append(
            Violation(
                path, 1, "frontmatter-unclosed", "error", "frontmatter never closes"
            )
        )
        return None, notes, False
    if raw is None:
        notes.append(
            Violation(
                path,
                1,
                "not-a-concept",
                "warning",
                "Markdown file has no frontmatter and is not a concept",
            )
        )
        return None, notes, True
    loaded, yaml_notes = _load_yaml(raw, path)
    notes.extend(yaml_notes)
    if not isinstance(loaded, dict):
        return None, notes, False
    if not _present(loaded.get("type")):
        notes.append(
            Violation(
                path,
                1,
                "not-a-concept",
                "warning",
                "Markdown file has no type and is not a concept",
            )
        )
        return None, notes, True
    type_value = loaded.get("type")
    if not isinstance(type_value, str):
        notes.append(
            Violation(
                path,
                1,
                "type-shape",
                "warning",
                "type is not a string, so this file is not a concept",
            )
        )
        return None, notes, True
    normalized, time_notes = _normalize_tree(loaded, path, raw)
    notes.extend(time_notes)
    frontmatter, family_notes = _normalize_families(normalized, path, raw)
    notes.extend(family_notes)
    okf_id = path[: -len(".md")] if path.casefold().endswith(".md") else path
    if path.casefold().endswith(".md"):
        okf_id = path[:-3]
    title = frontmatter.get("title")
    if not isinstance(title, str) or not title.strip():
        title = okf_id.rsplit("/", 1)[-1]
    else:
        title = title.strip()
    status = frontmatter.get("status") or "stable"
    if not isinstance(status, str):
        status = str(status)
    if status not in {"draft", "stable", "deprecated"} and "status" in frontmatter:
        notes.append(
            Violation(
                path,
                _line_of_value(raw, str(frontmatter.get("status"))),
                "status-unknown",
                "warning",
                f"status {status!r} is not draft, stable, or deprecated",
            )
        )
    trust, trust_notes = _trust_tier(frontmatter, path)
    notes.extend(trust_notes)
    superseded = frontmatter.get("superseded_by")
    superseded_raw = superseded if isinstance(superseded, str) else None
    try:
        slug = _slug(okf_id)
        validate_slug(slug)
    except Exception as exc:  # TopicError or a slug we cannot form
        notes.append(Violation(path, 1, "slug-invalid", "error", str(exc)))
        slug = ""
    if not slug:
        return None, notes, False
    return (
        _Parsed(
            okf_id=okf_id,
            slug=slug,
            path=path,
            title=title,
            body=body.strip(),
            type=type_value.strip(),
            frontmatter=frontmatter,
            raw_frontmatter=raw,
            trust_tier=trust,
            status=status if isinstance(status, str) else "stable",
            superseded_raw=superseded_raw,
        ),
        notes,
        False,
    )


def _normalize_families(
    data: dict, path: str, raw: str
) -> tuple[dict, list[Violation]]:
    """Apply the single-item and empty-value consumer rules.

    Unknown keys are kept. A family entry that lacks its required key is
    dropped from the working copy used for edges, but the original list is
    what we store when the shape is a list of mappings. String ``sources``
    stay as the producer wrote them; lenient import resolves them later.
    """
    notes: list[Violation] = []
    cleaned = dict(data)
    cleaned["tags"] = _string_list(cleaned.get("tags"), "tags", path, raw, notes)
    if "tags" in data and cleaned["tags"] is None:
        cleaned.pop("tags", None)
    elif cleaned["tags"] is None:
        cleaned.pop("tags", None)

    sources = cleaned.get("sources")
    if _blank(sources):
        cleaned.pop("sources", None)
    elif isinstance(sources, dict):
        cleaned["sources"] = [sources]
    elif isinstance(sources, str):
        notes.append(
            Violation(
                path,
                _line_of_value(raw, sources),
                "source-ignored",
                "warning",
                "sources entry has no resource",
            )
        )
    elif isinstance(sources, list):
        kept = []
        for entry in sources:
            if isinstance(entry, str):
                notes.append(
                    Violation(
                        path,
                        _line_of_value(raw, entry),
                        "source-ignored",
                        "warning",
                        f"sources entry {entry!r} has no resource",
                    )
                )
                kept.append(entry)
            elif isinstance(entry, dict):
                if not _present(entry.get("resource")):
                    notes.append(
                        Violation(
                            path,
                            1,
                            "source-ignored",
                            "warning",
                            "sources entry has no resource",
                        )
                    )
                else:
                    kept.append(entry)
            elif entry is not None:
                notes.append(
                    Violation(
                        path,
                        1,
                        "source-ignored",
                        "warning",
                        "sources entry has no resource",
                    )
                )
        if kept:
            cleaned["sources"] = kept
        else:
            cleaned.pop("sources", None)

    verified = cleaned.get("verified")
    if _blank(verified):
        cleaned.pop("verified", None)
    elif isinstance(verified, dict):
        cleaned["verified"] = [verified]
    elif isinstance(verified, list):
        kept = []
        for entry in verified:
            if (
                isinstance(entry, dict)
                and _present(entry.get("by"))
                and _present(entry.get("at"))
            ):
                kept.append(entry)
            else:
                notes.append(
                    Violation(
                        path,
                        1,
                        "verified-ignored",
                        "warning",
                        "verified event needs by and at",
                    )
                )
        if kept:
            cleaned["verified"] = kept
        else:
            cleaned.pop("verified", None)

    generated = cleaned.get("generated")
    if _blank(generated):
        cleaned.pop("generated", None)
    elif not isinstance(generated, dict) or not _present(generated.get("by")):
        notes.append(
            Violation(
                path,
                1,
                "generated-ignored",
                "warning",
                "generated needs by",
            )
        )
        cleaned.pop("generated", None)

    parameters = cleaned.get("parameters")
    if _blank(parameters):
        cleaned.pop("parameters", None)
    elif isinstance(parameters, dict):
        cleaned["parameters"] = [parameters]
    if isinstance(cleaned.get("parameters"), list):
        kept = []
        for entry in cleaned["parameters"]:
            if (
                isinstance(entry, dict)
                and _present(entry.get("name"))
                and _present(entry.get("type"))
            ):
                item = dict(entry)
                item.setdefault("required", False)
                kept.append(item)
            else:
                notes.append(
                    Violation(
                        path,
                        1,
                        "parameter-ignored",
                        "warning",
                        "parameters entry needs name and type",
                    )
                )
        if kept:
            cleaned["parameters"] = kept
        else:
            cleaned.pop("parameters", None)

    for key in ("resource", "description", "title", "status", "stale_after"):
        if key in cleaned and _blank(cleaned[key]):
            cleaned.pop(key)
    return cleaned, notes


def _string_list(value, key: str, path: str, raw: str, notes: list[Violation]):
    if _blank(value):
        return None
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        items = []
        for entry in value:
            if isinstance(entry, str):
                items.append(entry)
            elif entry is not None:
                notes.append(
                    Violation(
                        path,
                        1,
                        "tag-shape",
                        "warning",
                        f"{key} entry {entry!r} was kept as text",
                    )
                )
                items.append(str(entry))
        return items or None
    notes.append(
        Violation(path, 1, "tag-shape", "warning", f"{key} is not a list of strings")
    )
    return [str(value)]


def _trust_tier(frontmatter: dict, path: str) -> tuple[str, list[Violation]]:
    notes: list[Violation] = []
    generated = _instant((frontmatter.get("generated") or {}).get("at"))
    generated_raw = (frontmatter.get("generated") or {}).get("at")
    current_human = False
    current_other = False
    for event in frontmatter.get("verified") or []:
        if not isinstance(event, dict):
            continue
        instant = _instant(event.get("at"))
        if instant is None:
            continue
        if generated_raw is not None and generated is None:
            continue
        if generated is not None and instant < generated:
            continue
        actor = str(event.get("by") or "")
        if actor.startswith("human:"):
            current_human = True
        else:
            current_other = True
    if current_human:
        return "human-reviewed", notes
    if current_other:
        return "machine-confirmed", notes
    return "unverified", notes


def _finish_concept(
    item: _Parsed,
    text: str,
    index: _FileIndex,
    by_id: dict[str, _Parsed],
    bundle_version: str | None,
    fallback: bool,
    lenient: bool,
    violations: list[Violation],
) -> Concept:
    directory = item.path.rsplit("/", 1)[0] if "/" in item.path else ""
    edges: list[LinkEdge] = []
    missing: list[tuple[int, str]] = []
    asset_paths: list[str] = []
    body_start = text.find(item.body) if item.body else len(text)
    if body_start < 0:
        body_start = 0

    for ref in _body_refs(item.body, lenient=lenient):
        line = item.body.count("\n", 0, ref["start"]) + _line_of_offset(
            text, body_start
        )
        if ref["kind"] == "image":
            resolved = _resolve_reference(
                ref["target"], directory, index, fallback=False
            )
            if resolved.kind == "asset" and resolved.path:
                asset_paths.append(resolved.path)
            continue
        if ref["kind"] == "wikilink":
            if not lenient:
                violations.append(
                    Violation(
                        item.path,
                        line,
                        "wikilink-ignored",
                        "warning",
                        f"[[{ref['target']}]] is not an OKF link",
                    )
                )
                continue
            target_id = _resolve_wikilink(ref["target"], index)
            if target_id is None:
                missing.append((line, ref["target"]))
                violations.append(
                    Violation(
                        item.path,
                        line,
                        "missing-link",
                        "warning",
                        f"wikilink [[{ref['target']}]] does not match a concept",
                    )
                )
                continue
            edges.append(LinkEdge("link", "", target_id))
            continue
        resolved = _resolve_reference(
            ref["target"],
            directory,
            index,
            fallback=False,
        )
        _record_resolution(
            resolved,
            item,
            line,
            "link",
            "",
            edges,
            missing,
            asset_paths,
            violations,
            allow_missing=True,
        )

    frontmatter = item.frontmatter
    if lenient:
        frontmatter = _coerce_string_sources(frontmatter)
    for field_name, value in _path_values(frontmatter):
        if not isinstance(value, str) or _SCHEME.match(value):
            continue
        resolved = _resolve_reference(
            value, directory, index, fallback=fallback and not value.startswith("/")
        )
        line = _line_of_value(item.raw_frontmatter, value)
        if resolved.via_fallback:
            violations.append(
                Violation(
                    item.path,
                    line,
                    "v02-path-fallback",
                    "warning",
                    f"{field_name} {value!r} matched from the bundle root",
                )
            )
        looks_like_path = (
            "/" in value or value.startswith(".") or value.casefold().endswith(".md")
        )
        _record_resolution(
            resolved,
            item,
            line,
            "path",
            field_name,
            edges,
            missing,
            asset_paths,
            violations,
            allow_missing=looks_like_path and field_name != "superseded_by",
        )

    superseded_id = None
    if item.superseded_raw and item.status == "deprecated":
        resolved = _resolve_reference(
            item.superseded_raw,
            directory,
            index,
            fallback=fallback and not item.superseded_raw.startswith("/"),
        )
        if resolved.concept_id is not None:
            superseded_id = resolved.concept_id
        elif resolved.kind == "missing":
            violations.append(
                Violation(
                    item.path,
                    _line_of_value(item.raw_frontmatter, item.superseded_raw),
                    "missing-link",
                    "warning",
                    f"superseded_by {item.superseded_raw!r} does not match a concept",
                )
            )

    unique_edges = tuple(sorted(set(edges)))
    digests = []
    for rel in sorted(set(asset_paths)):
        # Filled by the caller from the bundle asset table. The hash is
        # attached in load_bundle after files are hashed; store the path
        # here and join below if we already know it. The join happens in
        # load_bundle by replacing this placeholder. See _attach_assets.
        digests.append(rel)
    del by_id, bundle_version
    return Concept(
        okf_id=item.okf_id,
        slug=item.slug,
        path=item.path,
        title=item.title,
        body=item.body,
        type=item.type,
        frontmatter=frontmatter,
        trust_tier=item.trust_tier,
        status=item.status,
        links=unique_edges,
        missing=tuple(sorted(set(missing))),
        assets=tuple((rel, "") for rel in digests),
        superseded_by=superseded_id,
    )


def _attach_asset_hashes(concept: Concept, hashes: dict[str, str]) -> Concept:
    assets = tuple(
        (rel, hashes[rel]) for rel, _digest in concept.assets if rel in hashes
    )
    return Concept(
        okf_id=concept.okf_id,
        slug=concept.slug,
        path=concept.path,
        title=concept.title,
        body=concept.body,
        type=concept.type,
        frontmatter=concept.frontmatter,
        trust_tier=concept.trust_tier,
        status=concept.status,
        links=concept.links,
        missing=concept.missing,
        assets=assets,
        superseded_by=concept.superseded_by,
    )


@dataclass(frozen=True)
class _Resolved:
    kind: str
    concept_id: str | None = None
    path: str | None = None
    via_fallback: bool = False


def _resolve_reference(
    raw: str, directory: str, index: _FileIndex, *, fallback: bool
) -> _Resolved:
    target, _fragment = _split_target(raw)
    if not target or _SCHEME.match(target):
        return _Resolved("url")
    primary = _join_path(directory, target)
    if primary is None:
        return _Resolved("external")
    found = _lookup(primary, index)
    if found is None and fallback and not target.startswith("/"):
        rooted = _join_path("", target if not target.startswith("/") else target[1:])
        if rooted is not None:
            found = _lookup(rooted, index)
            if found is not None:
                concept = _concept_for_path(found, index)
                kind = (
                    "concept"
                    if concept
                    else (
                        "asset" if not found.casefold().endswith(".md") else "markdown"
                    )
                )
                return _Resolved(kind, concept, found, via_fallback=True)
    if found is None:
        concept = _concept_for_path(primary, index)
        if concept is not None:
            return _Resolved("concept", concept, index.concept_paths[concept])
        return _Resolved("missing")
    concept = _concept_for_path(found, index)
    if concept is not None:
        return _Resolved("concept", concept, found)
    if found.casefold().endswith(".md"):
        return _Resolved("markdown", None, found)
    return _Resolved("asset", None, found)


def _lookup(path: str, index: _FileIndex) -> str | None:
    if path in index.files:
        return path
    folded = index.by_fold.get(path.casefold(), [])
    if len(folded) == 1:
        return folded[0]
    return None


def _concept_for_path(path: str, index: _FileIndex) -> str | None:
    if not path.casefold().endswith(".md"):
        return None
    okf_id = path[:-3]
    if okf_id in index.concept_paths and index.concept_paths[okf_id] == path:
        return okf_id
    folded = index.id_by_fold.get(okf_id.casefold())
    if (
        folded is not None
        and index.concept_paths.get(folded, "").casefold() == path.casefold()
    ):
        return folded
    return None


def _resolve_wikilink(target: str, index: _FileIndex) -> str | None:
    target = unicodedata.normalize("NFC", unquote(target.strip()))
    if target.casefold().endswith(".md"):
        target = target[:-3]
    if "/" in target:
        found = index.id_by_fold.get(target.casefold())
        return found
    stems = index.stems.get(target.casefold(), [])
    if len(stems) == 1:
        return stems[0]
    return index.id_by_fold.get(target.casefold())


def _record_resolution(
    resolved: _Resolved,
    item: _Parsed,
    line: int,
    kind: str,
    field_name: str,
    edges: list[LinkEdge],
    missing: list[tuple[int, str]],
    asset_paths: list[str],
    violations: list[Violation],
    *,
    allow_missing: bool,
) -> None:
    if (
        resolved.kind == "concept"
        and resolved.concept_id
        and resolved.concept_id != item.okf_id
    ):
        edges.append(LinkEdge(kind, field_name, resolved.concept_id))
    elif resolved.kind == "asset" and resolved.path:
        asset_paths.append(resolved.path)
    elif resolved.kind == "missing" and allow_missing:
        missing.append((line, field_name or "link"))
        violations.append(
            Violation(
                item.path,
                line,
                "missing-link",
                "warning",
                "link target is not in the bundle",
            )
        )
    elif resolved.kind == "missing" and field_name == "superseded_by":
        missing.append((line, field_name))


def _body_refs(body: str, *, lenient: bool) -> list[dict]:
    blanked = _blank_code(_blank_fences(body))
    refs: list[dict] = []
    defined: dict[str, str] = {}
    for match in _REF_DEF.finditer(blanked):
        label = match.group(1).strip().casefold()
        target = match.group(2) or match.group(3)
        # Footnote definitions ([^id]: text) are source attributions, not links.
        if target and not label.startswith("^"):
            defined[label] = target
    for match in _INLINE_LINK.finditer(blanked):
        refs.append(
            {"kind": "link", "target": _unwrap(match.group(2)), "start": match.start()}
        )
    for match in _REF_USE.finditer(blanked):
        label = (match.group(2) or match.group(1)).strip().casefold()
        target = defined.get(label)
        if target:
            refs.append({"kind": "link", "target": target, "start": match.start()})
    for label, target in defined.items():
        # Shortcut reference [label] when a definition exists and the brackets
        # are not already an inline or full reference link.
        pattern = re.compile(rf"(?<!!)\[{re.escape(label)}\](?!\(|\[|:)", re.IGNORECASE)
        for match in pattern.finditer(blanked):
            refs.append({"kind": "link", "target": target, "start": match.start()})
    for match in _WIKI.finditer(blanked):
        refs.append(
            {
                "kind": "wikilink",
                "target": match.group(1).strip(),
                "start": match.start(),
            }
        )
    for match in _IMAGE.finditer(blanked):
        refs.append(
            {"kind": "image", "target": _unwrap(match.group(2)), "start": match.start()}
        )
    refs.sort(key=lambda item: item["start"])
    return refs


def _blank_fences(text: str) -> str:
    lines = text.split("\n")
    output: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in lines:
        match = _FENCE.match(line)
        if fence_len == 0 and match:
            fence_char = match.group(2)[0]
            fence_len = len(match.group(2))
            output.append(" " * len(line))
            continue
        if fence_len and match and match.group(2)[0] == fence_char:
            if len(match.group(2)) >= fence_len and match.group(3).strip() == "":
                fence_len = 0
                output.append(" " * len(line))
                continue
        if fence_len:
            output.append(" " * len(line))
        else:
            output.append(line)
    return "\n".join(output)


def _blank_code(text: str) -> str:
    chars = list(text)
    index = 0
    size = len(chars)
    while index < size:
        if chars[index] != "`":
            index += 1
            continue
        end = index
        while end < size and chars[end] == "`":
            end += 1
        width = end - index
        cursor = end
        closed = False
        while cursor < size:
            if chars[cursor] != "`":
                cursor += 1
                continue
            close = cursor
            while close < size and chars[close] == "`":
                close += 1
            if close - cursor == width:
                for pos in range(index, close):
                    if chars[pos] != "\n":
                        chars[pos] = " "
                index = close
                closed = True
                break
            cursor = close
        if not closed:
            index = end
    return "".join(chars)


def _logs(
    texts: dict[str, str],
    concepts: list[Concept],
    index: _FileIndex,
    lenient: bool,
    fallback: bool,
    violations: list[Violation],
) -> list[LogEntry]:
    del fallback
    entries: list[LogEntry] = []
    by_title: dict[str, list[str]] = {}
    for concept in concepts:
        by_title.setdefault(concept.title.casefold(), []).append(concept.okf_id)
    for path in sorted(texts):
        if path.rsplit("/", 1)[-1].casefold() != "log.md":
            continue
        text = texts[path]
        _raw, body, error = _split_frontmatter(text)
        usable = text if error or _raw else body
        if _raw is not None and error is None:
            # The headings were validated against the whole file when
            # frontmatter is illegal. Parse the body so a fenced --- is
            # not required; log.md must not have frontmatter, and the
            # violation is already recorded.
            usable = body if body else text
        entries.extend(_parse_log(path, usable, index, by_title, lenient, violations))
    return entries


def _parse_log(
    path: str,
    text: str,
    index: _FileIndex,
    by_title: dict[str, list[str]],
    lenient: bool,
    violations: list[Violation],
) -> list[LogEntry]:
    del violations
    entries: list[LogEntry] = []
    current_date = ""
    current_ordinal = 0
    owner_lines: list[tuple[int, str]] | None = None
    owner_title = ""
    owner_line = 0

    def flush_owner() -> None:
        nonlocal owner_lines, owner_title
        if not owner_lines:
            return
        blob = "\n".join(line for _, line in owner_lines).strip()
        if blob:
            targets = _entry_targets(blob, index, lenient, by_title, owner_title)
            entries.append(
                LogEntry(path, owner_line, current_date, current_ordinal, blob, targets)
            )
        owner_lines = None
        owner_title = ""

    for number, line in enumerate(text.split("\n"), start=1):
        if line.startswith("## "):
            flush_owner()
            heading = line[3:].strip()
            date_match = _DATE.fullmatch(heading)
            owner_match = _OWNER_LOG.fullmatch(heading) if lenient else None
            if date_match:
                current_date = heading
                current_ordinal = 0
                continue
            if owner_match:
                owner_date = owner_match.group(1)
                if owner_date != current_date:
                    current_ordinal = 1
                else:
                    current_ordinal += 1
                current_date = owner_date
                owner_title = owner_match.group(2).split("|", 1)[-1].strip()
                owner_line = number
                owner_lines = [(number, line)]
                continue
            current_date = ""
            continue
        if owner_lines is not None:
            if line.startswith("# "):
                flush_owner()
                continue
            owner_lines.append((number, line))
            continue
        if not current_date:
            continue
        item = _INDEX_ITEM.match(line)
        if item is None:
            continue
        current_ordinal += 1
        blob = item.group(1).strip()
        targets = _entry_targets(blob, index, lenient, by_title, "")
        entries.append(
            LogEntry(path, number, current_date, current_ordinal, blob, targets)
        )
    flush_owner()
    return entries


def _entry_targets(
    text: str,
    index: _FileIndex,
    lenient: bool,
    by_title: dict[str, list[str]],
    title_hint: str,
) -> tuple[str, ...]:
    found: list[str] = []
    for ref in _body_refs(text, lenient=lenient):
        if ref["kind"] == "wikilink":
            if not lenient:
                continue
            target = _resolve_wikilink(ref["target"], index)
        elif ref["kind"] == "image":
            continue
        else:
            resolved = _resolve_reference(ref["target"], "", index, fallback=False)
            target = resolved.concept_id
        if target:
            found.append(target)
    if lenient and title_hint:
        titled = by_title.get(title_hint.casefold(), [])
        if len(titled) == 1:
            found.append(titled[0])
        else:
            stemmed = index.stems.get(_slug_piece(title_hint), [])
            if len(stemmed) == 1:
                found.append(stemmed[0])
    return tuple(sorted(set(found)))


def _path_values(frontmatter: dict) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    resource = frontmatter.get("resource")
    if isinstance(resource, str):
        values.append(("resource", resource))
    for entry in frontmatter.get("sources") or []:
        if isinstance(entry, dict) and isinstance(entry.get("resource"), str):
            values.append(("sources.resource", entry["resource"]))
    computation = frontmatter.get("computation")
    if isinstance(computation, str):
        values.append(("computation", computation))
    executor = frontmatter.get("executor") or {}
    if isinstance(executor, dict) and isinstance(executor.get("resource"), str):
        values.append(("executor.resource", executor["resource"]))
    attester = frontmatter.get("attester") or {}
    if isinstance(attester, dict) and isinstance(attester.get("resource"), str):
        values.append(("attester.resource", attester["resource"]))
    superseded = frontmatter.get("superseded_by")
    if isinstance(superseded, str):
        values.append(("superseded_by", superseded))
    return values


def _coerce_string_sources(frontmatter: dict) -> dict:
    sources = frontmatter.get("sources")
    if isinstance(sources, str):
        sources = [sources]
    if not isinstance(sources, list):
        return frontmatter
    coerced = []
    changed = False
    for entry in sources:
        if isinstance(entry, str):
            coerced.append({"resource": entry})
            changed = True
        else:
            coerced.append(entry)
    if not changed:
        return frontmatter
    copied = dict(frontmatter)
    copied["sources"] = coerced
    return copied


def _normalize_tree(value, path: str, raw: str) -> tuple[object, list[Violation]]:
    notes: list[Violation] = []

    def walk(item, key_path: str):
        if isinstance(item, datetime) or isinstance(item, date):
            instant = _instant(item)
            if instant is None:
                notes.append(
                    Violation(
                        path,
                        1,
                        "timestamp",
                        "warning",
                        f"{key_path} is not an RFC 3339 timestamp",
                    )
                )
                return str(item)
            return _canonical(instant)
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                if _blank(child):
                    continue
                child_path = f"{key_path}.{key}" if key_path else str(key)
                result[str(key)] = walk(child, child_path)
            return result
        if isinstance(item, list):
            return [walk(child, key_path) for child in item if not _blank(child)]
        if isinstance(item, str) and _is_timestamp_key(key_path):
            instant = _instant(item)
            if instant is None:
                notes.append(
                    Violation(
                        path,
                        _line_of_value(raw, item),
                        "timestamp",
                        "warning",
                        f"{key_path} value {item!r} is not an RFC 3339 "
                        "date or date-time",
                    )
                )
                return item
            return _canonical(instant)
        return item

    return walk(value, ""), notes


def _is_timestamp_key(key_path: str) -> bool:
    return key_path.endswith(
        (
            "generated.at",
            "verified.at",
            "stale_after",
            "last_modified",
            "usage_window.from",
            "usage_window.to",
        )
    )


def _instant(value) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return None
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if not isinstance(value, str):
        return None
    text = value.strip()
    matched = _DATE.fullmatch(text)
    if matched:
        year, month, day = (int(part) for part in matched.groups())
        try:
            return datetime(year, month, day, tzinfo=UTC)
        except ValueError:
            return None
    if not _DATE_TIME.fullmatch(text):
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _canonical(instant: datetime) -> str:
    instant = instant.astimezone(UTC).replace(tzinfo=None)
    if instant.microsecond:
        text = instant.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0")
        return text + "Z"
    return instant.strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(okf_id: str) -> str:
    folded = unicodedata.normalize("NFC", okf_id.casefold())
    parts = []
    for part in folded.split("/"):
        cleaned = []
        for char in part:
            if char.isascii() and (char.isalnum() or char in "._-"):
                cleaned.append(char)
            else:
                cleaned.append("-")
        segment = re.sub(r"[._-]{2,}", "-", "".join(cleaned)).strip("._-")
        if segment:
            parts.append(segment)
    slug = "/".join(parts)
    if not slug:
        slug = "concept-" + hashlib.sha256(okf_id.encode()).hexdigest()[:12]
    if len(slug) > 200:
        digest = hashlib.sha256(okf_id.encode()).hexdigest()[:10]
        slug = slug[:189].rstrip("._/-") + "-" + digest
    return slug


def _slug_piece(text: str) -> str:
    return _slug(text)


def _join_path(directory: str, target: str) -> str | None:
    target = unicodedata.normalize("NFC", unquote(target))
    if target.startswith("/"):
        parts: list[str] = []
    else:
        parts = [part for part in directory.split("/") if part]
    for part in target.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part)
    return unicodedata.normalize("NFC", "/".join(parts))


def _split_target(raw: str) -> tuple[str, str]:
    text = raw.strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1]
    if "#" in text:
        target, fragment = text.split("#", 1)
        return target.strip(), fragment
    return text, ""


def _unwrap(target: str) -> str:
    target = target.strip()
    if target.startswith("<") and target.endswith(">"):
        return target[1:-1]
    return target


def _present(value) -> bool:
    return not _blank(value)


def _blank(value) -> bool:
    if value is None:
        return True
    if value == "" or value == [] or value == {}:
        return True
    return False


def _line_of_value(raw: str, value: str) -> int:
    for number, line in enumerate(raw.split("\n"), start=2):
        if value and value in line:
            return number
    return 1


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _version_allows_fallback(version: str | None) -> bool:
    if version is None or version == "":
        return True
    try:
        parts = tuple(int(part) for part in version.split("."))
    except ValueError:
        return False
    return parts <= (0, 2)


def _with_asset_hashes(
    bundle_concepts: list[Concept], assets: tuple[tuple[str, str], ...]
) -> tuple[Concept, ...]:
    hashes = dict(assets)
    return tuple(_attach_asset_hashes(concept, hashes) for concept in bundle_concepts)
