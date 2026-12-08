"""JSON representation shared by the wiki CLI and HTTP API."""


def bundle_report(bundle) -> dict:
    return {
        "okf_version": "0.3",
        "bundle_okf_version": bundle.okf_version,
        "lenient": bundle.lenient,
        "conformant": bundle.conformant,
        "concepts": [
            {"id": concept.okf_id, "slug": concept.slug, "type": concept.type}
            for concept in bundle.concepts
        ],
        "violations": [item.as_dict() for item in bundle.violations],
        "assets": [{"path": path, "sha256": digest} for path, digest in bundle.assets],
        "skipped_markdown": list(bundle.skipped_markdown),
        "ignored": list(bundle.ignored),
    }
