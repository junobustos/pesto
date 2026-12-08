"""Synthetic-only regression coverage for uploaded image evidence."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SANITIZER = ROOT / ".github/scripts/sanitize_image_reports.py"
SENTINEL = "synthetic-private-value-do-not-publish"


def test_component_preserves_scalar_license_expression_only():
    component = runpy.run_path(str(SANITIZER))["component"]
    assert component(
        {
            "licenses": [
                {"license": {"id": "MIT", "name": "MIT License", "text": SENTINEL}},
                {
                    "expression": "MIT OR Apache-2.0",
                    "bom-ref": SENTINEL,
                    "acknowledgement": SENTINEL,
                    "properties": [{"value": SENTINEL}],
                },
                {"expression": {"private": SENTINEL}},
            ]
        }
    ) == {
        "licenses": [
            {"license": {"id": "MIT", "name": "MIT License"}},
            {"expression": "MIT OR Apache-2.0"},
        ]
    }


def test_sanitizer_publishes_only_allowlisted_evidence(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    output = tmp_path / "image-reports"
    image = {
        "Id": "sha256:abc",
        "RepoTags": ["pesto:ci"],
        "RepoDigests": ["pesto@sha256:def"],
        "Os": "linux",
        "Architecture": "amd64",
        "Size": 12345,
        "Config": {
            "Env": [f"PRIVATE={SENTINEL}"],
            "Labels": {"private": SENTINEL},
            "Cmd": ["serve", SENTINEL],
        },
        "ContainerConfig": {"Env": [SENTINEL]},
        "History": [{"CreatedBy": SENTINEL}],
    }
    scan = {
        "SchemaVersion": 2,
        "ArtifactName": SENTINEL,
        "Metadata": {"ImageID": "sha256:abc", "ImageConfig": image["Config"]},
        "Results": [
            {
                "Target": SENTINEL,
                "Class": "os-pkgs",
                "Type": "debian",
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2026-0000",
                        "PkgName": "example",
                        "InstalledVersion": "1",
                        "FixedVersion": "2",
                        "Severity": "HIGH",
                        "Description": SENTINEL,
                        "VendorSeverity": {"private": SENTINEL},
                    }
                ],
                "Secrets": [
                    {
                        "RuleID": "example-rule",
                        "Category": "general",
                        "Severity": "CRITICAL",
                        "Match": SENTINEL,
                        "Code": {"Lines": [{"Content": SENTINEL}]},
                        "Title": SENTINEL,
                        "StartLine": 7,
                        "EndLine": 7,
                    }
                ],
                "Licenses": [{"Name": "MIT", "Severity": "LOW", "Text": SENTINEL}],
                "UnknownFutureField": SENTINEL,
            }
        ],
    }
    package = {
        "bom-ref": "pkg:pypi/example@1",
        "type": "library",
        "name": "example",
        "version": "1",
        "purl": "pkg:pypi/example@1",
        "licenses": [{"license": {"id": "MIT", "text": SENTINEL}}],
        "properties": [{"name": "image:config:Env", "value": SENTINEL}],
        "description": SENTINEL,
        "externalReferences": [{"url": SENTINEL}],
        "evidence": {"identity": SENTINEL},
        "components": [{"type": "library", "name": "nested", "properties": [SENTINEL]}],
    }
    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {
                "bom-ref": "root-image",
                "type": "container",
                "name": "pesto",
                **image,
            },
            "properties": [{"name": "private", "value": SENTINEL}],
        },
        "components": [package],
        "dependencies": [
            {"ref": "root-image", "dependsOn": ["pkg:pypi/example@1"]},
            {"ref": "pkg:pypi/example@1", "dependsOn": []},
        ],
        "properties": [{"name": "private", "value": SENTINEL}],
        "UnknownFutureField": SENTINEL,
    }
    for name, data in (
        ("image-inspect.json", [image]),
        ("security-and-licenses.json", scan),
        ("sbom.cdx.json", sbom),
    ):
        (raw / name).write_text(json.dumps(data))

    assert SANITIZER.is_file(), "Image evidence needs an allowlist sanitizer"
    result = subprocess.run(
        [sys.executable, str(SANITIZER), str(raw), str(output)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert SENTINEL not in result.stdout + result.stderr
    assert sorted(p.name for p in output.iterdir()) == [
        "image-summary.json",
        "sbom.sanitized.cdx.json",
        "security-and-licenses.sanitized.json",
    ]
    reports = {p.name: json.loads(p.read_text()) for p in output.iterdir()}
    assert SENTINEL not in json.dumps(reports)
    assert reports["image-summary.json"] == {
        key: image[key]
        for key in ("Id", "RepoTags", "RepoDigests", "Os", "Architecture", "Size")
    }
    sanitized_scan = reports["security-and-licenses.sanitized.json"]
    assert sanitized_scan == {
        "SchemaVersion": 2,
        "Results": [
            {
                "Class": "os-pkgs",
                "Type": "debian",
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2026-0000",
                        "PkgName": "example",
                        "InstalledVersion": "1",
                        "FixedVersion": "2",
                        "Severity": "HIGH",
                    }
                ],
                "Secrets": [
                    {
                        "RuleID": "example-rule",
                        "Category": "general",
                        "Severity": "CRITICAL",
                        "StartLine": 7,
                        "EndLine": 7,
                    }
                ],
                "Licenses": [{"Name": "MIT", "Severity": "LOW"}],
            }
        ],
    }
    sanitized_sbom = reports["sbom.sanitized.cdx.json"]
    assert sanitized_sbom["metadata"] == {
        "component": {"bom-ref": "root-image", "type": "container", "name": "pesto"}
    }
    assert sanitized_sbom["components"] == [
        {
            "bom-ref": "pkg:pypi/example@1",
            "type": "library",
            "name": "example",
            "version": "1",
            "purl": "pkg:pypi/example@1",
            "licenses": [{"license": {"id": "MIT"}}],
            "components": [{"type": "library", "name": "nested"}],
        }
    ]
    assert sanitized_sbom["dependencies"] == sbom["dependencies"]
    # Sanitizing must not rewrite the private scanner inputs.
    assert SENTINEL in (raw / "image-inspect.json").read_text()


@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("security-and-licenses.json", json.dumps(SENTINEL)),
        ("security-and-licenses.json", "{}"),
        ("security-and-licenses.json", "{" + SENTINEL),
        ("image-inspect.json", "[]"),
        ("sbom.cdx.json", "{}"),
    ],
)
def test_sanitizer_withholds_invalid_input_without_echoing_raw_values(
    tmp_path, filename, payload
):
    raw = tmp_path / "raw"
    raw.mkdir()
    output = tmp_path / "image-reports"
    (raw / "image-inspect.json").write_text('[{"Id": "sha256:abc", "Size": 1}]')
    (raw / "security-and-licenses.json").write_text(
        '{"SchemaVersion": 2, "Results": []}'
    )
    (raw / "sbom.cdx.json").write_text(
        '{"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1}'
    )
    (raw / filename).write_text(payload)
    result = subprocess.run(
        [sys.executable, str(SANITIZER), str(raw), str(output)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == "Image report sanitization failed; raw details withheld\n"
    assert result.stdout == ""
    assert not output.exists()
