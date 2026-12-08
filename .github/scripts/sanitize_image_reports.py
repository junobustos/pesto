"""Project private Docker/Trivy reports onto a small publishable allowlist.

This intentionally drops image configuration, scan targets and secret snippets,
plus CycloneDX metadata except allowlisted root identity, as well as properties,
descriptions and external references.
Package/image identifiers and license identifiers remain review evidence, not
an assertion that an arbitrary image is safe to publish. No raw input is logged.
"""

import json
import sys
from pathlib import Path


def select(data, fields):
    """Keep only named scalar values; never copy an unexpected nested object."""
    return {
        key: data[key]
        for key in fields
        if key in data and isinstance(data[key], (str, int, float, bool))
    }


def component(data):
    result = select(data, ("bom-ref", "type", "group", "name", "version", "purl"))
    if "licenses" in data:
        result["licenses"] = [
            {
                **select(item, ("expression",)),
                **(
                    {"license": select(item["license"], ("id", "name"))}
                    if "license" in item
                    else {}
                ),
            }
            for item in data["licenses"]
            if "license" in item or select(item, ("expression",))
        ]
    if "components" in data:
        result["components"] = [component(item) for item in data["components"]]
    return result


def sanitize(raw, output):
    image = json.loads((raw / "image-inspect.json").read_text())[0]
    scan = json.loads((raw / "security-and-licenses.json").read_text())
    sbom = json.loads((raw / "sbom.cdx.json").read_text())
    if not isinstance(scan, dict) or scan.get("SchemaVersion") != 2:
        raise ValueError("Unsupported scan report")
    if not isinstance(sbom, dict) or sbom.get("bomFormat") != "CycloneDX":
        raise ValueError("Unsupported SBOM report")
    summary = select(image, ("Id", "Os", "Architecture", "Variant", "Size"))
    for key in ("RepoTags", "RepoDigests"):
        if key in image:
            summary[key] = [item for item in image[key] if isinstance(item, str)]
    clean_scan = select(scan, ("SchemaVersion",))
    clean_scan["Results"] = []
    finding_fields = {
        "Vulnerabilities": (
            "VulnerabilityID",
            "PkgName",
            "InstalledVersion",
            "FixedVersion",
            "Status",
            "Severity",
        ),
        "Secrets": ("RuleID", "Category", "Severity", "StartLine", "EndLine"),
        "Licenses": ("Name", "Category", "PkgName", "Severity", "Confidence"),
    }
    for item in scan.get("Results", []):
        result = select(item, ("Class", "Type"))
        for key, fields in finding_fields.items():
            if key in item:
                result[key] = [select(finding, fields) for finding in item[key]]
        clean_scan["Results"].append(result)
    clean_sbom = select(sbom, ("bomFormat", "specVersion", "version"))
    # Retain the root's allowlisted identity so dependency refs still resolve.
    if "component" in sbom.get("metadata", {}):
        clean_sbom["metadata"] = {"component": component(sbom["metadata"]["component"])}
    clean_sbom["components"] = [component(item) for item in sbom.get("components", [])]
    clean_sbom["dependencies"] = [
        {
            **select(item, ("ref",)),
            "dependsOn": [
                ref for ref in item.get("dependsOn", []) if isinstance(ref, str)
            ],
        }
        for item in sbom.get("dependencies", [])
    ]
    # Read and project every input before creating any uploadable files.
    output.mkdir(parents=True, exist_ok=True)
    for name, data in (
        ("image-summary.json", summary),
        ("security-and-licenses.sanitized.json", clean_scan),
        ("sbom.sanitized.cdx.json", clean_sbom),
    ):
        (output / name).write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    try:
        sanitize(Path(sys.argv[1]), Path(sys.argv[2]))
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        print("Image report sanitization failed; raw details withheld", file=sys.stderr)
        raise SystemExit(1) from None
