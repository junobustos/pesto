#!/usr/bin/env python3
"""Offline installed-image notice inventory; no imports of installed packages.

Run inside the image with a read-only root and a separate empty output mount.
This collects evidence, not a legal clearance or corresponding-source archive.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from email.parser import Parser
from pathlib import Path
from typing import Any
from urllib.parse import quote


def collect(root, output, image_id, max_bytes=48 * 1024 * 1024):
    """Copy installed license bytes and metadata to a new versioned bundle."""
    root, output = Path(root).resolve(), Path(output).absolute()
    if output.is_symlink() or (output.exists() and any(output.iterdir())):
        raise ValueError("output must be an empty real directory")
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "image_id": image_id,
        "components": [],
        "files": [],
        "issues": [],
        "source_packages": [],
    }
    files = {}
    total = 0

    def resolve(path):
        """Resolve image links in the image namespace, never the host namespace."""
        pending = list(path.relative_to(root).parts)
        parts = []
        links = 0
        while pending:
            part = pending.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not parts:
                    raise ValueError("link escapes image root")
                parts.pop()
                continue
            candidate = root.joinpath(*parts, part)
            if candidate.is_symlink():
                links += 1
                if links > 40:
                    raise ValueError("symlink cycle or excessive depth")
                target = Path(os.readlink(candidate))
                if target.is_absolute():
                    parts = []
                pending = (
                    list(target.parts[1:] if target.is_absolute() else target.parts)
                    + pending
                )
            else:
                parts.append(part)
        return root.joinpath(*parts)

    def walk(path, ancestors=frozenset()):
        try:
            real = resolve(path)
            if real.is_dir():
                if real in ancestors:
                    raise ValueError("directory symlink cycle")
                for child in sorted(real.iterdir()):
                    yield from walk(path / child.name, ancestors | {real})
            elif real.is_file():
                yield path
            else:
                raise ValueError("missing or nonregular file")
        except (OSError, ValueError) as exc:
            manifest["issues"].append(
                {"path": "/" + path.relative_to(root).as_posix(), "reason": str(exc)}
            )

    def copy(path):
        nonlocal total
        source = "/" + path.relative_to(root).as_posix()
        if source in files:
            return source
        real = resolve(path)
        if not real.is_file():
            raise ValueError("missing or nonregular file")
        if total + real.stat().st_size > max_bytes:
            raise ValueError("license bundle exceeds byte budget")
        data = real.read_bytes()
        total += len(data)
        if total > max_bytes:
            raise ValueError("license bundle exceeds byte budget")
        target = "files/" + source.lstrip("/")
        destination = output / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        item = {
            "source": source,
            "bundle_path": target,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        files[source] = item
        return source

    status = root / "var/lib/dpkg/status"
    if status.exists():
        copy(status)
        for paragraph in resolve(status).read_text().split("\n\n"):
            fields = Parser().parsestr(paragraph)
            if fields.get("Status") != "install ok installed":
                continue
            name, version = fields["Package"], fields["Version"]
            source = fields.get("Source", name).split()
            source_name = source[0]
            source_version = source[1].strip("()") if len(source) > 1 else version
            record = {
                "ecosystem": "debian",
                "name": name,
                "version": version,
                "architecture": fields.get("Architecture"),
                "source_package": source_name,
                "source_version": source_version,
                "license_files": [],
            }
            for path in walk(root / "usr/share/doc" / name):
                if path.name.lower().startswith(
                    ("copyright", "license", "licence", "copying", "notice", "authors")
                ) or any(
                    part.lower() in {"licenses", "licences"}
                    or part.lower().endswith(".licenses")
                    for part in path.relative_to(root / "usr/share/doc" / name).parts[
                        :-1
                    ]
                ):
                    record["license_files"].append(copy(path))
            manifest["components"].append(record)
        manifest["source_packages"] = [
            dict(name=n, version=v)
            for n, v in sorted(
                {
                    (c["source_package"], c["source_version"])
                    for c in manifest["components"]
                }
            )
        ]
    common = root / "usr/share/common-licenses"
    if common.exists():
        for path in walk(common):
            copy(path)

    prefixes = ("license", "licence", "copying", "copyright", "notice", "authors")
    sites = sorted(
        set(root.glob("app/.venv/lib/python*/site-packages"))
        | set(root.glob("usr/local/lib/python*/site-packages"))
        | set(root.glob("usr/lib/python*/dist-packages"))
    )
    for site in sites:
        entries = list(walk(site))
        notices = set()
        for path in entries:
            if path.name.lower().startswith(prefixes) or any(
                part.lower() in {"licenses", "licences"}
                or part.lower().endswith(".licenses")
                for part in path.relative_to(site).parts[:-1]
            ):
                notices.add(copy(path))
        for metadata in entries:
            if metadata.name != "METADATA" or not metadata.parent.name.endswith(
                ".dist-info"
            ):
                continue
            fields = Parser().parsestr(resolve(metadata).read_text(errors="replace"))
            location = "/" + metadata.parent.relative_to(root).as_posix()
            declared = set()
            for value in fields.get_all("License-File", []):
                if Path(value).is_absolute() or ".." in Path(value).parts:
                    manifest["issues"].append(
                        {"path": location, "reason": "unsafe declared License-File"}
                    )
                    continue
                candidates = [
                    metadata.parent / "licenses" / value,
                    metadata.parent / value,
                ]
                found = False
                for candidate in candidates:
                    try:
                        if resolve(candidate).is_file():
                            declared.add(copy(candidate))
                            found = True
                            break
                    except (OSError, ValueError) as exc:
                        manifest["issues"].append(
                            {"path": location, "reason": str(exc)}
                        )
                if not found:
                    manifest["issues"].append(
                        {
                            "path": location,
                            "reason": "missing declared License-File: " + value,
                        }
                    )
            owned = set()
            record_path = metadata.parent / "RECORD"
            if resolve(record_path).is_file():
                for row in csv.reader(resolve(record_path).read_text().splitlines()):
                    if row:
                        # Normalize RECORD paths without touching the host.
                        owned.add(
                            os.path.normpath(
                                "/"
                                + str(metadata.parent.parent.relative_to(root) / row[0])
                            )
                        )
            license_files = sorted(
                declared
                | {p for p in notices if p.startswith(location + "/") or p in owned}
            )
            metadata_files = [copy(metadata)]
            for name in ("RECORD", "WHEEL", "INSTALLER", "top_level.txt"):
                path = metadata.parent / name
                if resolve(path).is_file():
                    metadata_files.append(copy(path))
            record = {
                "ecosystem": "python",
                "name": fields.get("Name", ""),
                "version": fields.get("Version", ""),
                "location": location,
                "license_expression": fields.get("License-Expression"),
                "license_text": fields.get("License"),
                "license_classifiers": [
                    v
                    for v in fields.get_all("Classifier", [])
                    if v.startswith("License ::")
                ],
                "declared_license_files": fields.get_all("License-File", []),
                "license_files": license_files,
                "metadata_files": metadata_files,
                "review_status": "texts-collected-not-reviewed"
                if license_files
                else "missing-license-file",
            }
            manifest["components"].append(record)
        for vendor_txt in (p for p in entries if p.name == "vendor.txt"):
            vendor_location = "/" + vendor_txt.parent.relative_to(root).as_posix()
            for line in resolve(vendor_txt).read_text().splitlines():
                line = line.split("#", 1)[0].strip()
                if "==" not in line:
                    continue
                name, version = line.split("==", 1)
                directory = name.lower().replace("-", "_").replace(".", "/")
                prefix = vendor_location + "/" + directory + "/"
                license_files = sorted(p for p in notices if p.startswith(prefix))
                manifest["components"].append(
                    {
                        "ecosystem": "python-vendored",
                        "name": name,
                        "version": version,
                        "location": vendor_location,
                        "license_files": license_files,
                        "metadata_files": [copy(vendor_txt)],
                        "evidence_basis": (
                            "vendor.txt pinned inventory; paths are name-based "
                            "candidates, not legal clearance"
                        ),
                    }
                )
    for path in (
        root / "etc/os-release",
        root / "etc/debian_version",
        root / "etc/apt/sources.list.d/debian.sources",
    ):
        if path.exists():
            copy(path)
    for pattern in (
        "app/LICENSE*",
        "app/THIRD_PARTY_NOTICES*",
        "usr/local/lib/python*/LICENSE*",
        "app/pesto_server/playground/vendor/*",
    ):
        for path in sorted(root.glob(pattern)):
            for entry in walk(path):
                copy(entry)
    for component in manifest["components"]:
        component.setdefault(
            "review_status",
            "texts-collected-not-reviewed"
            if component["license_files"]
            else "missing-license-file",
        )
    manifest["components"].sort(
        key=lambda c: (c["ecosystem"], c["name"], c["version"], c.get("location", ""))
    )
    manifest["unassigned_license_files"] = sorted(
        set(files)
        - {
            p
            for c in manifest["components"]
            for p in c["license_files"] + c.get("metadata_files", [])
        }
    )
    manifest["files"] = sorted(files.values(), key=lambda f: f["source"])
    encoded = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    if total + len(encoded) > max_bytes:
        raise ValueError("license bundle including manifest exceeds byte budget")
    (output / "manifest.json").write_bytes(encoded)
    return manifest


def parse_dsc(data, name, version, base_url):
    """Read Debian's SHA-256 source artifact table; do not imply PGP verification."""
    text = data.decode("utf-8")
    if text.startswith("-----BEGIN PGP SIGNED MESSAGE-----"):
        text = text.split("\n\n", 1)[1].split("-----BEGIN PGP SIGNATURE-----", 1)[0]
        text = text.replace("\n- ", "\n")
    fields = Parser().parsestr(text)
    if fields.get("Source") != name or fields.get("Version") != version:
        raise ValueError("source identity mismatch")
    result = []
    for row in fields.get("Checksums-Sha256", "").splitlines():
        if not row.strip():
            continue
        digest, size, filename = row.split()
        if not re.fullmatch(r"[a-fA-F0-9]{64}", digest) or not size.isdecimal():
            raise ValueError("invalid source hash or size")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_~:-]*", filename):
            raise ValueError("unsafe source filename")
        result.append(
            {
                "filename": filename,
                "size": int(size),
                "sha256": digest.lower(),
                "url": base_url + quote(filename),
            }
        )
    if not result:
        raise ValueError("missing source SHA-256 table")
    return result


def plan_sources(manifest_path, output, fetch=None):
    """Fetch bounded .dsc/API metadata ONLY. Never download source tarballs.

    Output is an unverified acquisition plan, not a corresponding-source offer.
    curl uses host trust; HTTPS verification is never disabled.
    """
    manifest_path, output = Path(manifest_path), Path(output)
    manifest = json.loads(manifest_path.read_text())
    if output.is_symlink() or (output.exists() and any(output.iterdir())):
        raise ValueError("output must be an empty real directory")
    output.mkdir(parents=True, exist_ok=True)

    def download(url):
        return subprocess.run(
            [
                "curl",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-time",
                "15",
                "--max-filesize",
                "1048576",
                url,
            ],
            check=True,
            capture_output=True,
        ).stdout

    fetch = fetch or download

    def resolve_source(source):
        name, version = source["name"], source["version"]
        record: dict[str, Any] = dict(
            source, status="unresolved", artifacts=[], attempts=[]
        )
        data, url = b"", ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name) or not re.fullmatch(
            r"[0-9][A-Za-z0-9.+:~_-]*", version
        ):
            record["error"] = (
                "nonliteral/invalid source identity; must not repair masked versions"
            )
            return record, None
        directory = name[:4] if name.startswith("lib") else name[0]
        filename = name + "_" + version.split(":", 1)[-1] + ".dsc"
        pool = "pool/main/" + directory + "/" + name + "/"
        bases = [
            "https://deb.debian.org/debian/" + pool,
            "https://security.debian.org/debian-security/" + pool,
        ]
        for base in bases:
            url = base + quote(filename)
            try:
                data = fetch(url)
                record["artifacts"] = parse_dsc(data, name, version, base)
                break
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                record["attempts"].append({"url": url, "error": type(exc).__name__})
        else:
            # Removed versions can still be recovered by content hash from snapshot.
            try:
                api = (
                    "https://snapshot.debian.org/mr/package/"
                    + quote(name)
                    + "/"
                    + quote(version)
                    + "/srcfiles"
                )
                hashes = json.loads(fetch(api))["result"]
                found = False
                for entry in hashes:
                    digest = entry["hash"]
                    if not re.fullmatch(r"[a-f0-9]{40}", digest):
                        raise ValueError("invalid snapshot hash")
                    infos = json.loads(
                        fetch("https://snapshot.debian.org/mr/file/" + digest + "/info")
                    )["result"]
                    for info in infos:
                        if info["name"] == filename:
                            base = (
                                "https://snapshot.debian.org/archive/"
                                + info["archive_name"]
                                + "/"
                                + info["first_seen"]
                                + info["path"].rstrip("/")
                                + "/"
                            )
                            url = "https://snapshot.debian.org/file/" + digest
                            data = fetch(url)
                            if hashlib.sha1(data).hexdigest() != digest:
                                raise ValueError("snapshot content hash mismatch")
                            record["artifacts"] = parse_dsc(data, name, version, base)
                            found = True
                            break
                    if found:
                        break
                if not found:
                    raise ValueError("matching .dsc unavailable")
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                record["error"] = (
                    type(exc).__name__ + ": exact source metadata unavailable"
                )
                return record, None
        record.update(
            status="metadata-resolved-unverified-signature",
            dsc={
                "filename": filename,
                "url": url,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
            },
        )
        return record, data

    records = []
    metadata_bytes = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for record, data in pool.map(resolve_source, manifest["source_packages"]):
            records.append(record)
            if data is not None:
                metadata_bytes += len(data)
                if metadata_bytes > 8 * 1024 * 1024:
                    raise ValueError("source metadata exceeds byte budget")
                (output / record["dsc"]["filename"]).write_bytes(data)
    artifacts = {(a["sha256"], a["size"]) for r in records for a in r["artifacts"]}
    plan = {
        "image_id": manifest["image_id"],
        "input_manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "source_packages": records,
        "download_bytes_deduplicated": sum(size for _, size in artifacts),
        "unresolved": sum(r["status"] == "unresolved" for r in records),
        "clearance": False,
        "source_archives_downloaded": False,
    }
    (output / "source-plan.json").write_text(
        json.dumps(plan, indent=2, sort_keys=True) + "\n"
    )
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image-id")
    parser.add_argument(
        "--plan-sources",
        type=Path,
        help="manifest to resolve online; fetch .dsc metadata only",
    )
    parser.add_argument("--max-bytes", type=int, default=48 * 1024 * 1024)
    args = parser.parse_args()
    if args.plan_sources:
        result = plan_sources(args.plan_sources, args.output)
        print(
            json.dumps(
                {
                    "sources": len(result["source_packages"]),
                    "unresolved": result["unresolved"],
                    "download_bytes_deduplicated": result[
                        "download_bytes_deduplicated"
                    ],
                }
            )
        )
    else:
        if not args.image_id:
            parser.error("--image-id is required for collection")
        result = collect(args.root, args.output, args.image_id, args.max_bytes)
        print(
            json.dumps(
                {
                    "components": len(result["components"]),
                    "files": len(result["files"]),
                    "issues": len(result["issues"]),
                }
            )
        )


if __name__ == "__main__":
    main()
