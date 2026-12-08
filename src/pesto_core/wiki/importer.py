"""Write an OKF bundle into topics, pinned gists, links, and log memories.

The bundle is already parsed. This module does not read the filesystem.
Re-running with the same bundle creates no new topics, gist versions, or
memories. A changed page publishes one new gist through compare-and-swap.
Nothing is deleted.

Log entries and the asset catalog are ordinary memories. Their provenance
``source_id`` is the identity used on the next run. A changed entry adds a
new memory that supersedes the previous one.

Gists are stored without a text embedding. An embedding depends on the local
model revision, which is not part of the bundle, so two machines would
otherwise be able to write different vectors for the same page.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pesto_core.long_term.topics import TopicError
from pesto_core.memory_base.schemas import Memory, MemoryProvenance
from pesto_core.reference_frame.schemas import ReferenceFrame

from .okf import OKF_SPEC_COMMIT, OKF_VERSION, Bundle, Concept, LogEntry

ASSET_SOURCE_ID = "okf-assets"
_LOG_PREFIX = "okf-log:"
# These cannot be represented twice, so lenient mode still stops.
_FATAL_EVEN_LENIENT = frozenset(
    {"bundle-root", "case-collision", "slug-collision", "slug-invalid"}
)
_SKIP_CONCEPT = frozenset({"gist-empty", "gist-too-long", "title-too-long"})


class ImportRefusedError(Exception):
    """The bundle is not safe to write. ``bundle.violations`` says why."""

    def __init__(self, bundle: Bundle):
        self.bundle = bundle
        count = len(bundle.errors())
        super().__init__(f"import refused: {count} OKF error(s)")


def _blocked(bundle: Bundle, concept: Concept) -> str | None:
    for violation in bundle.violations:
        if violation.path == concept.path and violation.rule in _SKIP_CONCEPT:
            if violation.severity == "error":
                return violation.rule
    return None


def blocking_errors(bundle: Bundle) -> list:
    """Errors that stop a write. Lenient mode still stops on collisions."""
    if not bundle.lenient:
        return list(bundle.errors())
    return [item for item in bundle.errors() if item.rule in _FATAL_EVEN_LENIENT]


async def import_bundle(
    store,
    bundle: Bundle,
    *,
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    dry_run: bool = False,
) -> dict:
    """Create or update topics for ``bundle``. Returns a JSON-ready report.

    ``dry_run`` reads the namespace and reports create, update, or skip
    without writing. A strict bundle with errors raises ``ImportRefusedError``
    and writes nothing. ``--lenient`` parsing is already reflected on
    ``bundle``; this function still refuses a slug or case collision.
    """
    fatal = blocking_errors(bundle)
    if fatal:
        raise ImportRefusedError(bundle)
    namespace = await store.get_namespace(tenant_id, namespace_id)
    if namespace is None:
        raise ValueError(
            f"namespace {namespace_id} was not found for tenant {tenant_id}"
        )

    existing_logs = await store.find_memories_by_source_prefix(
        tenant_id, namespace_id, _LOG_PREFIX
    )
    existing_assets = await store.find_memories_by_source_prefix(
        tenant_id, namespace_id, ASSET_SOURCE_ID
    )

    topics: list[dict] = []
    gists: list[dict] = []
    gist_ids: dict[str, int] = {}
    topic_ids: dict[str, int] = {}
    skipped_slugs: set[str] = set()

    for concept in bundle.concepts:
        reason = _blocked(bundle, concept)
        if reason is not None:
            topics.append(
                {"slug": concept.slug, "okf_id": concept.okf_id, "action": "skip"}
            )
            gists.append({"slug": concept.slug, "action": "skip", "revision": None})
            skipped_slugs.add(concept.slug)
            continue
        topic_report, gist_report, gist_id, topic_id = await _sync_concept(
            store,
            bundle,
            concept,
            tenant_id=tenant_id,
            namespace_id=namespace_id,
            agent_id=agent_id,
            dry_run=dry_run,
        )
        topics.append(topic_report)
        gists.append(gist_report)
        if gist_id is not None:
            gist_ids[concept.okf_id] = gist_id
        if topic_id is not None:
            topic_ids[concept.okf_id] = topic_id

    changing = {
        concept.okf_id
        for concept, gist in zip(bundle.concepts, gists, strict=True)
        if gist["action"] in {"create", "update"}
    }
    links = await _sync_links(
        store, bundle, gist_ids, changing, tenant_id, dry_run, skipped_slugs
    )
    relations = await _sync_supersedes(
        store,
        bundle,
        gist_ids,
        changing,
        tenant_id,
        namespace_id,
        agent_id,
        dry_run,
        skipped_slugs,
    )
    memories = await _sync_logs(
        store,
        bundle,
        existing_logs,
        topic_ids,
        tenant_id=tenant_id,
        namespace_id=namespace_id,
        agent_id=agent_id,
        dry_run=dry_run,
    )
    catalog = await _sync_assets(
        store,
        bundle,
        existing_assets,
        tenant_id=tenant_id,
        namespace_id=namespace_id,
        agent_id=agent_id,
        dry_run=dry_run,
    )
    if catalog is not None:
        memories.append(catalog)

    missing = [
        {"path": concept.path, "line": line, "target": target}
        for concept in bundle.concepts
        if concept.slug not in skipped_slugs
        for line, target in concept.missing
    ]
    return {
        "okf_version": OKF_VERSION,
        "spec": OKF_SPEC_COMMIT,
        "bundle_okf_version": bundle.okf_version,
        "lenient": bundle.lenient,
        "dry_run": dry_run,
        "conformant": bundle.conformant,
        "violations": [item.as_dict() for item in bundle.violations],
        "topics": topics,
        "gists": gists,
        "links": links,
        "relations": relations,
        "memories": memories,
        "assets": [{"path": path, "sha256": digest} for path, digest in bundle.assets],
        "missing_links": missing,
        "skipped_markdown": list(bundle.skipped_markdown),
        "ignored": list(bundle.ignored),
    }


async def _sync_concept(
    store,
    bundle: Bundle,
    concept: Concept,
    *,
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    dry_run: bool,
) -> tuple[dict, dict, int | None, int | None]:
    found = await store.find_topic(tenant_id, namespace_id, concept.slug)
    metadata = concept.metadata(bundle.okf_version)
    provenance = _provenance(concept, metadata)
    if found is None:
        if dry_run:
            return (
                {"slug": concept.slug, "okf_id": concept.okf_id, "action": "create"},
                {"slug": concept.slug, "action": "create", "revision": 1},
                None,
                None,
            )
        created = await store.create_topic(
            tenant_id,
            namespace_id,
            concept.slug,
            agent_id,
            title=concept.title,
            pinned=True,
            allow_dream_overwrite=False,
        )
        page = await _publish(
            store,
            tenant_id,
            namespace_id,
            concept,
            provenance,
            expected=0,
            agent_id=agent_id,
        )
        return (
            {"slug": concept.slug, "okf_id": concept.okf_id, "action": "create"},
            {
                "slug": concept.slug,
                "action": "create",
                "revision": page["gist_revision"],
            },
            page["gist"]["action_id"],
            created["topic_id"],
        )

    action = "skip"
    if not dry_run:
        if found["title"] != concept.title:
            await store.update_topic(
                tenant_id,
                namespace_id,
                concept.slug,
                title=concept.title,
                update_title=True,
            )
            action = "update"
        if not found["pinned"]:
            await store.set_topic_pinned(tenant_id, namespace_id, concept.slug, True)
            action = "update"
        if found["allow_dream_overwrite"]:
            await store.update_topic(
                tenant_id,
                namespace_id,
                concept.slug,
                allow_dream_overwrite=False,
                update_allow_dream_overwrite=True,
            )
            action = "update"
    elif (
        found["title"] != concept.title
        or not found["pinned"]
        or found["allow_dream_overwrite"]
    ):
        action = "update"

    page = await store.get_topic(tenant_id, namespace_id, concept.slug)
    current = page["gist"] if page else None
    same = (
        current is not None
        and current["text"] == concept.body
        and (current.get("provenance") or {}).get("okf") == metadata
    )
    if same:
        return (
            {"slug": concept.slug, "okf_id": concept.okf_id, "action": action},
            {
                "slug": concept.slug,
                "action": "skip",
                "revision": page["gist_revision"],
            },
            current["action_id"],
            found["topic_id"],
        )
    if dry_run:
        revision = (page["gist_revision"] if page else 0) + 1
        return (
            {"slug": concept.slug, "okf_id": concept.okf_id, "action": action},
            {"slug": concept.slug, "action": "update", "revision": revision},
            current["action_id"] if current else None,
            found["topic_id"],
        )
    expected = page["gist_revision"] if page else 0
    published = await _publish(
        store,
        tenant_id,
        namespace_id,
        concept,
        provenance,
        expected=expected,
        agent_id=agent_id,
    )
    return (
        {"slug": concept.slug, "okf_id": concept.okf_id, "action": action},
        {
            "slug": concept.slug,
            "action": "update",
            "revision": published["gist_revision"],
        },
        published["gist"]["action_id"],
        found["topic_id"],
    )


async def _publish(
    store,
    tenant_id: str,
    namespace_id: str,
    concept: Concept,
    provenance: dict,
    *,
    expected: int,
    agent_id: str,
) -> dict:
    try:
        return await store.set_topic_gist(
            tenant_id,
            namespace_id,
            concept.slug,
            concept.body,
            expected,
            agent_id,
            origin="manual",
            provenance=provenance,
        )
    except TopicError as exc:
        if exc.code != "conflict" or exc.gist_revision is None:
            raise
        return await store.set_topic_gist(
            tenant_id,
            namespace_id,
            concept.slug,
            concept.body,
            exc.gist_revision,
            agent_id,
            origin="manual",
            provenance=provenance,
        )


def _provenance(concept: Concept, metadata: dict) -> dict:
    return {
        "v": 1,
        "source_type": "imported",
        "source_id": f"okf:{concept.okf_id}",
        "verified": False,
        "okf": metadata,
    }


async def _sync_links(
    store,
    bundle: Bundle,
    gist_ids: dict[str, int],
    changing: set[str],
    tenant_id: str,
    dry_run: bool,
    skipped: set[str],
) -> list[dict]:
    reports = []
    seen: set[tuple[str, str]] = set()
    for concept in bundle.concepts:
        if concept.slug in skipped:
            continue
        for edge in concept.links:
            key = (concept.okf_id, edge.target)
            if key in seen:
                continue
            seen.add(key)
            source_id = gist_ids.get(concept.okf_id)
            target_id = gist_ids.get(edge.target)
            item = {
                "from": concept.okf_id,
                "to": edge.target,
                "kind": edge.kind,
                "field": edge.field,
            }
            pending = concept.okf_id in changing or edge.target in changing
            if dry_run and (source_id is None or target_id is None or pending):
                item["action"] = "create"
                reports.append(item)
                continue
            if source_id is None or target_id is None:
                item["action"] = "skip"
                reports.append(item)
                continue
            if dry_run:
                linked = await store.get_linked_action_ids(tenant_id, [source_id])
                exists = target_id in linked.get(source_id, [])
                item["action"] = "skip" if exists else "create"
                reports.append(item)
                continue
            created = await store.add_link(tenant_id, source_id, target_id)
            item["action"] = "create" if created else "skip"
            reports.append(item)
    reports.sort(
        key=lambda item: (item["from"], item["to"], item["kind"], item["field"])
    )
    return reports


async def _sync_supersedes(
    store,
    bundle: Bundle,
    gist_ids: dict[str, int],
    changing: set[str],
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    dry_run: bool,
    skipped: set[str],
) -> list[dict]:
    reports = []
    by_id = {concept.okf_id: concept for concept in bundle.concepts}
    for concept in bundle.concepts:
        if concept.slug in skipped or not concept.superseded_by:
            continue
        replacement = by_id.get(concept.superseded_by)
        if replacement is None or replacement.slug in skipped:
            continue
        source = gist_ids.get(replacement.okf_id)
        target = gist_ids.get(concept.okf_id)
        item = {
            "type": "supersedes",
            "from": replacement.okf_id,
            "to": concept.okf_id,
            "action": "skip",
        }
        pending = concept.okf_id in changing or replacement.okf_id in changing
        if dry_run and (source is None or target is None or pending):
            item["action"] = "create"
            reports.append(item)
            continue
        if source is None or target is None or source == target:
            item["action"] = "skip"
            reports.append(item)
            continue
        page = await store.get_topic(tenant_id, namespace_id, concept.slug)
        relations = (page or {}).get("gist", {}) or {}
        relations = relations.get("relations") or []
        exists = any(
            edge["type"] == "supersedes"
            and edge["direction"] == "incoming"
            and edge["other_action_id"] == source
            for edge in relations
        )
        if exists or dry_run:
            item["action"] = "skip" if exists else "create"
            reports.append(item)
            continue
        result = await store.add_relation(
            tenant_id, source, target, "supersedes", agent_id
        )
        item["action"] = "create" if result["created"] else "skip"
        reports.append(item)
    reports.sort(key=lambda item: (item["from"], item["to"]))
    return reports


async def _sync_logs(
    store,
    bundle: Bundle,
    existing: list[dict],
    topic_ids: dict[str, int],
    *,
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    dry_run: bool,
) -> list[dict]:
    reports = []
    known = list(existing)
    for entry in bundle.log_entries:
        reports.append(
            await _sync_one_memory(
                store,
                known,
                text=entry.text,
                source_id=entry.source_id,
                prefix=entry.identity_prefix,
                topic_id=_single_topic(entry, topic_ids),
                topic_slug=_single_slug(entry, bundle),
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                agent_id=agent_id,
                dry_run=dry_run,
                ambiguous=len(entry.targets) > 1,
            )
        )
    return reports


def _single_topic(entry: LogEntry, topic_ids: dict[str, int]) -> int | None:
    if len(entry.targets) != 1:
        return None
    return topic_ids.get(entry.targets[0])


def _single_slug(entry: LogEntry, bundle: Bundle) -> str | None:
    if len(entry.targets) != 1:
        return None
    for concept in bundle.concepts:
        if concept.okf_id == entry.targets[0]:
            return concept.slug
    return None


async def _sync_assets(
    store,
    bundle: Bundle,
    existing: list[dict],
    *,
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    dry_run: bool,
) -> dict | None:
    if not bundle.assets and not existing:
        return None
    catalog = json.dumps(
        [{"path": path, "sha256": digest} for path, digest in bundle.assets],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(catalog.encode()).hexdigest()[:16]
    report = await _sync_one_memory(
        store,
        list(existing),
        text=catalog,
        source_id=f"{ASSET_SOURCE_ID}:{digest}",
        prefix=f"{ASSET_SOURCE_ID}:",
        topic_id=None,
        topic_slug=None,
        tenant_id=tenant_id,
        namespace_id=namespace_id,
        agent_id=agent_id,
        dry_run=dry_run,
        ambiguous=False,
        pin=True,
    )
    return report


async def _sync_one_memory(
    store,
    known: list[dict],
    *,
    text: str,
    source_id: str,
    prefix: str,
    topic_id: int | None,
    topic_slug: str | None,
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    dry_run: bool,
    ambiguous: bool,
    pin: bool = False,
) -> dict:
    exact = [row for row in known if row["source_id"] == source_id]
    report: dict[str, Any] = {
        "source_id": source_id,
        "topic": topic_slug,
        "ambiguous": ambiguous,
        "action": "skip",
    }
    if exact:
        if pin and not dry_run and not any(row["pinned"] for row in exact):
            await store.set_memory_pinned(tenant_id, exact[-1]["action_id"], True)
        return report
    previous = [
        row
        for row in known
        if isinstance(row.get("source_id"), str) and row["source_id"].startswith(prefix)
    ]
    report["action"] = "create"
    if dry_run:
        return report
    saved = await store.add_memory(
        tenant_id,
        agent_id,
        Memory(
            action=text,
            reference_frame=ReferenceFrame(),
            provenance=MemoryProvenance(
                source_type="imported",
                source_id=source_id,
                verified=False,
            ),
        ),
        {},
        namespace_id=namespace_id,
        topic_id=topic_id,
    )
    action_id = saved["action_id"]
    if pin:
        await store.set_memory_pinned(tenant_id, action_id, True)
    if previous:
        prior = max(previous, key=lambda row: row["action_id"])
        await store.add_relation(
            tenant_id, action_id, prior["action_id"], "supersedes", agent_id
        )
    known.append(
        {
            "action_id": action_id,
            "text": text,
            "source_id": source_id,
            "pinned": pin,
            "archived": False,
        }
    )
    return report
