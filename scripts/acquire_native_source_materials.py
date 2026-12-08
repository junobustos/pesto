#!/usr/bin/env python3
"""Acquire exact named native source materials without builds or installs.

Use an external sidecar, not the image build context. HEAD precedes archive GET;
128 MiB/response, 192 MiB saved/transferred per invocation, 5 GiB disk floor.
Existing output is resumable only through verified provenance records. Release
archives include generated build inputs absent from bare Git source snapshots.
HTTPS/checksum correspondence is not signature verification or legal clearance.
"""

import argparse
import hashlib
import json
import shutil
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

FLOOR = 5368709120
CAP = 128 * 1024 * 1024
TOTAL_CAP = 192 * 1024 * 1024
GCC_COMMIT = "6988efa6f931cad0cd7b4c809c3cd612d7538369"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Acquisition:
    def __init__(self, output):
        self.output = output.resolve()
        self.output.mkdir(exist_ok=True)
        self.index = self.output / "provenance.json"
        previous = json.loads(self.index.read_text()) if self.index.exists() else {}
        self.records = previous.get("records", [])
        self.failures = []
        self.transferred = 0
        for record in self.records:
            record["final_url"] = urlunsplit(
                urlsplit(record["final_url"])._replace(query="", fragment="")
            )
            target = self.output / record["path"]
            if (
                not target.is_file()
                or target.stat().st_size != record["size"]
                or sha256(target) != record["sha256"]
            ):
                raise ValueError(f"previous artifact changed: {target}")

    def checkpoint(self):
        report = {
            "scope": (
                "Publisher-declared release archives and SBOM-named distro SRPMs; "
                "no rebuild, RPM signature verification or complete static closure"
            ),
            "records": self.records,
            "failures": self.failures,
            "bytes_saved": sum(r["size"] for r in self.records),
            "bytes_transferred_this_run": self.transferred,
            "free_bytes_after": shutil.disk_usage(self.output).free,
            "limits": {
                "response_bytes": CAP,
                "total_bytes": TOTAL_CAP,
                "free_floor_bytes": FLOOR,
            },
        }
        self.index.write_text(json.dumps(report, indent=2) + "\n")
        return report

    def get(self, name, url, expected=None, archive=False):
        target = self.output / name
        if not target.is_relative_to(self.output) or ".." in Path(name).parts:
            raise ValueError("unsafe output path")
        for record in self.records:
            if record["path"] == name:
                if record["url"] != url or (expected and record["sha256"] != expected):
                    raise ValueError("existing provenance does not match request")
                return target
        if target.exists():
            raise ValueError(f"unindexed output exists: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        headers = {"User-Agent": "Pesto-native-materials/2"}
        remaining = min(
            CAP,
            TOTAL_CAP - self.transferred,
            TOTAL_CAP - sum(r["size"] for r in self.records),
        )
        declared = None
        if archive:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers, method="HEAD"), timeout=90
            ) as response:
                declared = int(response.headers["Content-Length"])
            if declared > remaining:
                raise ValueError(
                    f"HEAD size {declared} exceeds remaining cap {remaining}"
                )
            if shutil.disk_usage(self.output).free < FLOOR + declared + 65536:
                raise ValueError("HEAD size would cross 5 GiB floor")
        digest = hashlib.sha256()
        size = 0
        try:
            request = urllib.request.Request(url, headers=headers)
            with (
                urllib.request.urlopen(request, timeout=90) as response,
                target.open("xb") as stream,
            ):
                # CDN redirects may carry expiring bearer query parameters.
                final_url = urlunsplit(
                    urlsplit(response.url)._replace(query="", fragment="")
                )
                while chunk := response.read(min(1024 * 1024, remaining - size + 1)):
                    self.transferred += len(chunk)
                    size += len(chunk)
                    if size > remaining:
                        raise ValueError("download byte cap exceeded")
                    if shutil.disk_usage(self.output).free < FLOOR + len(chunk) + 65536:
                        raise ValueError("5 GiB floor would be crossed")
                    stream.write(chunk)
                    digest.update(chunk)
            if declared is not None and size != declared:
                raise ValueError("HEAD/download size mismatch")
            if expected and digest.hexdigest() != expected:
                raise ValueError("publisher checksum mismatch")
            self.records.append(
                {
                    "path": name,
                    "url": url,
                    "final_url": final_url,
                    "head_size": declared,
                    "size": size,
                    "sha256": digest.hexdigest(),
                    "expected_sha256": expected,
                }
            )
            self.checkpoint()
            return target
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def attempt(self, name, url, **kwargs):
        try:
            return self.get(name, url, **kwargs)
        except (OSError, ValueError, KeyError) as error:
            self.failures.append({"path": name, "url": url, "error": str(error)})
            self.checkpoint()
            return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.output.parent.is_dir():
        parser.error("output parent must exist")
    if shutil.disk_usage(args.output.parent).free < FLOOR + TOTAL_CAP:
        parser.error("5 GiB floor reserve unavailable")
    acquisition = Acquisition(args.output)
    try:
        releases = (
            ("postgresql-18.0.tar.bz2", "https://ftp.postgresql.org/pub/source/v18.0/"),
            (
                "openssl-3.5.4.tar.gz",
                "https://github.com/openssl/openssl/releases/download/openssl-3.5.4/",
            ),
        )
        for name, base in releases:
            checksum = acquisition.attempt(name + ".sha256", base + name + ".sha256")
            if checksum:
                expected = checksum.read_text().split()[0]
                if len(expected) != 64 or any(
                    c not in "0123456789abcdef" for c in expected
                ):
                    raise ValueError("invalid publisher SHA256")
                acquisition.attempt(name, base + name, expected=expected, archive=True)
        base = "https://repo.almalinux.org/vault/8.10/BaseOS/Source/Packages/"
        for name in (
            "gcc-8.5.0-28.el8_10.alma.1.src.rpm",
            "openssl-1.1.1k-14.el8_6.src.rpm",
            "krb5-1.18.2-32.el8_10.src.rpm",
            "e2fsprogs-1.45.6-7.el8_10.src.rpm",
            "libselinux-2.9-10.el8_10.src.rpm",
            "keyutils-1.5.10-9.el8.src.rpm",
            "cyrus-sasl-2.1.27-6.el8_5.src.rpm",
            "pcre2-10.32-3.el8_6.src.rpm",
        ):
            acquisition.attempt(name, base + name, archive=True)
        for path in ("SPECS/gcc.spec", ".gcc.metadata"):
            acquisition.attempt(
                "almalinux-gcc/" + path,
                f"https://git.almalinux.org/rpms/gcc/raw/commit/{GCC_COMMIT}/{path}",
            )
        acquisition.attempt(
            "almalinux-gcc-tag-list.json",
            "https://git.almalinux.org/api/v1/repos/rpms/gcc/tags?limit=100&page=1",
        )
    finally:
        report = acquisition.checkpoint()
    print(json.dumps(report, indent=2))
    if report["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
