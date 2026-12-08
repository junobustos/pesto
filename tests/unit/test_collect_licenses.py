"""Small synthetic filesystem tests, not release license evidence."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "collect_licenses.py"


def load_collector():
    assert SCRIPT.exists(), "license collector has not been implemented"
    spec = importlib.util.spec_from_file_location("collect_licenses", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


def test_collects_exact_versioned_bytes_and_nested_notices(tmp_path):
    root = tmp_path / "root"
    site = "app/.venv/lib/python3.13/site-packages"
    put(root, f"{site}/demo-1.2.dist-info/METADATA", "Name: demo\nVersion: 1.2\n")
    notice = put(root, f"{site}/demo-1.2.dist-info/licenses/LICENSE", "Synthetic MIT\n")
    put(root, f"{site}/demo/vendor/NOTICE", "Synthetic embedded attribution\n")
    out = tmp_path / "out"
    manifest = load_collector().collect(root, out, "sha256:fixture")
    record = next(c for c in manifest["components"] if c["name"] == "demo")
    assert record["version"] == "1.2"
    assert record["license_files"]
    files = {f["source"]: f for f in manifest["files"]}
    key = "/" + str(notice.relative_to(root))
    assert files[key]["sha256"] == hashlib.sha256(notice.read_bytes()).hexdigest()
    assert (out / files[key]["bundle_path"]).read_bytes() == notice.read_bytes()
    assert f"/{site}/demo/vendor/NOTICE" in files
    assert json.loads((out / "manifest.json").read_text()) == manifest


def test_debian_status_sources_and_root_relative_doc_links(tmp_path):
    root = tmp_path / "root"
    put(
        root,
        "var/lib/dpkg/status",
        "Package: libdemo\nStatus: install ok installed\nArchitecture: arm64\n"
        "Version: 1:2.3-4+b1\nSource: demo (1:2.3-4)\n\nPackage: removed\n"
        "Status: deinstall ok config-files\nVersion: 1\n",
    )
    put(
        root,
        "usr/share/doc/demo/copyright",
        "LGPL-2.1; see /usr/share/common-licenses/LGPL-2.1\n",
    )
    put(root, "usr/share/common-licenses/LGPL-2.1", "Full synthetic license\n")
    put(root, "usr/share/doc/demo/licenses/embedded/MIT", "Embedded terms\n")
    (root / "usr/share/doc/libdemo").symlink_to("/usr/share/doc/demo")
    out = tmp_path / "out"
    manifest = load_collector().collect(root, out, "fixture")
    debs = [c for c in manifest["components"] if c["ecosystem"] == "debian"]
    assert len(debs) == 1
    assert debs[0]["version"] == "1:2.3-4+b1"
    assert debs[0]["source_package"] == "demo"
    assert debs[0]["source_version"] == "1:2.3-4"
    assert debs[0]["license_files"] == [
        "/usr/share/doc/libdemo/copyright",
        "/usr/share/doc/libdemo/licenses/embedded/MIT",
    ]
    assert manifest["source_packages"] == [{"name": "demo", "version": "1:2.3-4"}]
    assert "/usr/share/common-licenses/LGPL-2.1" in {
        f["source"] for f in manifest["files"]
    }


def test_python_record_ownership_vendored_metadata_and_safe_links(tmp_path):
    root = tmp_path / "root"
    site = "usr/local/lib/python3.13/site-packages"
    dist = f"{site}/demo-1.dist-info"
    put(root, f"{dist}/METADATA", "Name: demo\nVersion: 1\nLicense-File: LICENSE\n")
    put(root, f"{dist}/RECORD", "demo/vendor/NOTICE,,\n")
    put(root, f"{site}/demo/vendor/NOTICE", "Embedded attribution\n")
    put(
        root,
        f"{site}/demo/vendor/inner-2.dist-info/METADATA",
        "Name: inner\nVersion: 2\n",
    )
    put(root, f"{dist}/real", "Safe\n")
    (root / dist / "LICENSE").symlink_to("real")
    (root / dist / "NOTICE-loop").symlink_to("NOTICE-loop")
    (root / dist / "COPYING-escape").symlink_to("../../../../../../../../outside")
    manifest = load_collector().collect(root, tmp_path / "out", "fixture")
    demo = next(c for c in manifest["components"] if c["name"] == "demo")
    assert f"/{site}/demo/vendor/NOTICE" in demo["license_files"]
    assert f"/{dist}/LICENSE" in demo["license_files"]
    assert any(c["name"] == "inner" for c in manifest["components"])
    assert len(manifest["issues"]) == 2
    assert not any(
        "escape" in f["source"] or "loop" in f["source"] for f in manifest["files"]
    )


def test_missing_license_evidence_is_explicit_and_inline_license_retained(tmp_path):
    root = tmp_path / "root"
    put(
        root,
        "app/.venv/lib/python3.13/site-packages/demo-1.dist-info/METADATA",
        "Name: demo\nVersion: 1\nLicense: Synthetic inline permission\n",
    )
    manifest = load_collector().collect(root, tmp_path / "out", "fixture")
    assert manifest["components"][0]["license_text"] == "Synthetic inline permission"
    assert manifest["components"][0]["review_status"] == "missing-license-file"


def test_rejects_existing_output_and_byte_overrun(tmp_path):
    root = tmp_path / "root"
    put(root, "usr/share/common-licenses/MIT", "large synthetic file")
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="budget"):
        load_collector().collect(root, out, "fixture", max_bytes=2)
    # A failed/incomplete run cannot leave a success manifest.
    assert not (out / "manifest.json").exists()
    put(out, "existing", "do not overwrite")
    with pytest.raises(ValueError, match="empty"):
        load_collector().collect(root, out, "fixture")


def test_preserves_project_and_python_runtime_notices(tmp_path):
    root = tmp_path / "root"
    put(root, "app/LICENSE", "Project MIT")
    put(root, "app/THIRD_PARTY_NOTICES.md", "Project attribution")
    put(
        root,
        "app/pesto_server/playground/vendor/cytoscape.min.js",
        "/* retained notices */",
    )
    put(root, "usr/local/lib/python3.13/LICENSE.txt", "Python and bundled notices")
    manifest = load_collector().collect(root, tmp_path / "out", "fixture")
    assert len(manifest["files"]) == 4


def test_inventory_vendor_txt_components_and_license_trees(tmp_path):
    root = tmp_path / "root"
    vendor = "usr/local/lib/python3.13/site-packages/pip/_vendor"
    put(
        root,
        f"{vendor}/vendor.txt",
        "# exact installed vendoring list\n"
        "CacheControl==0.14.4\n    certifi==2026.10.19\n",
    )
    put(root, f"{vendor}/cachecontrol/LICENSE.txt", "MIT fixture")
    put(root, f"{vendor}/certifi/LICENSE", "MPL fixture")
    put(root, "etc/os-release", 'ID=debian\nVERSION_ID="13"\n')
    manifest = load_collector().collect(root, tmp_path / "out", "fixture")
    vendors = [c for c in manifest["components"] if c["ecosystem"] == "python-vendored"]
    assert [(c["name"], c["version"]) for c in vendors] == [
        ("CacheControl", "0.14.4"),
        ("certifi", "2026.10.19"),
    ]
    assert all(c["license_files"] for c in vendors)
    assert any(f["source"] == "/etc/os-release" for f in manifest["files"])


def test_declared_custom_license_and_manifest_budget(tmp_path):
    root = tmp_path / "root"
    dist = "app/.venv/lib/python3.13/site-packages/custom-1.dist-info"
    put(
        root,
        dist + "/METADATA",
        "Name: custom\nVersion: 1\nLicense-File: legal/terms.txt\n",
    )
    put(root, dist + "/licenses/legal/terms.txt", "Custom upstream terms\n")
    manifest = load_collector().collect(root, tmp_path / "out", "fixture")
    assert manifest["components"][0]["license_files"] == [
        "/" + dist + "/licenses/legal/terms.txt"
    ]
    with pytest.raises(ValueError, match="budget"):
        load_collector().collect(root, tmp_path / "small", "fixture", max_bytes=100)


def test_plan_sources_fetches_metadata_only_and_preserves_invalid_tokens(tmp_path):
    collector = load_collector()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "image_id": "fixture",
                "source_packages": [
                    {"name": "demo", "version": "1:2.3-4"},
                    {"name": "masked", "version": "1.****"},
                ],
            }
        )
    )
    data = (
        "Source: demo\nVersion: 1:2.3-4\nChecksums-Sha256:\n "
        + "a" * 64
        + " 123 demo_2.3.orig.tar.xz\n"
    ).encode()
    requested = []

    def fetch(url):
        requested.append(url)
        assert url.endswith("demo_2.3-4.dsc")
        return data

    plan = collector.plan_sources(manifest, tmp_path / "source-metadata", fetch=fetch)
    assert len(requested) == 1
    assert plan["download_bytes_deduplicated"] == 123
    assert plan["unresolved"] == 1
    assert plan["source_packages"][1]["version"] == "1.****"
    assert plan["source_archives_downloaded"] is False
    assert plan["clearance"] is False
    assert (
        json.loads((tmp_path / "source-metadata/source-plan.json").read_text()) == plan
    )
    assert (tmp_path / "source-metadata/demo_2.3-4.dsc").read_bytes() == data


def test_dsc_source_plan_pins_exact_version_size_and_sha256():
    collector = load_collector()
    data = (
        "Format: 3.0 (quilt)\nSource: demo\nVersion: 1:2.3-4\n"
        "Checksums-Sha256:\n "
        + "a" * 64
        + " 123 demo_2.3.orig.tar.xz\n "
        + "b" * 64
        + " 42 demo_2.3-4.debian.tar.xz\n"
    ).encode()
    artifacts = collector.parse_dsc(
        data, "demo", "1:2.3-4", "https://example.invalid/pool/"
    )
    assert sum(a["size"] for a in artifacts) == 165
    assert artifacts[0]["sha256"] == "a" * 64
    assert artifacts[0]["url"] == "https://example.invalid/pool/demo_2.3.orig.tar.xz"
    with pytest.raises(ValueError, match="identity"):
        collector.parse_dsc(data, "demo", "2.3-5", "https://example.invalid/")
    with pytest.raises(ValueError, match="filename"):
        collector.parse_dsc(
            data.replace(b"demo_2.3.orig.tar.xz", b"../evil"),
            "demo",
            "1:2.3-4",
            "https://example.invalid/",
        )
