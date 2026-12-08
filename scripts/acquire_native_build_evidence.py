#!/usr/bin/env python3
"""Bounded primary-evidence retrieval; never executes downloaded code.

Only supplements a fresh output tree. 16 MiB per response, 32 MiB total,
5 GiB host free-space floor. Existing native supplement files are untouched.
The output is evidence/candidates, not a corresponding-source attestation.
"""

import hashlib
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

FLOOR = 5368709120
CAP = 16 * 1024 * 1024
COMMIT = "1a8f65a371da3c691111cd4a81141f2cb698eafa"
IMAGE = "sha256:070cbe0e40af796ba7df75694dacb2160c5ad9397d73b44b313c8251c60197d1"


def main():
    out = Path(sys.argv[1])
    if out.exists():
        raise SystemExit("output must not exist")
    if shutil.disk_usage(out.parent).free < FLOOR + 32 * 1024 * 1024:
        raise SystemExit("5 GiB floor reserve unavailable")
    out.mkdir()
    records = []
    failures = []
    total = 0

    def save(name, data, **provenance):
        nonlocal total
        total += len(data)
        if total > 32 * 1024 * 1024:
            raise ValueError("total byte cap")
        path = out / name
        if shutil.disk_usage(out).free < FLOOR + len(data) + 65536:
            raise ValueError("5 GiB floor would be crossed")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        records.append(
            dict(
                path=name,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                **provenance,
            )
        )

    def get(name, url, expected=None):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Pesto-native-source-evidence/1"}
            )
            with urllib.request.urlopen(req, timeout=45) as response:
                data = response.read(CAP + 1)
                final = urlunsplit(
                    urlsplit(response.url)._replace(query="", fragment="")
                )
            if len(data) > CAP:
                raise ValueError("per-response byte cap")
            if expected and hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("published SHA256 mismatch")
            save(name, data, url=url, final_url=final, expected_sha256=expected)
            return data
        except (OSError, ValueError) as error:
            failures.append(dict(url=url, error=str(error)))
            return None

    # Exact installed publisher-provided auditwheel provenance, with source-file hashes.
    code = """import json,base64
from pathlib import Path
p=Path("/app/.venv/lib/python3.13/site-packages")
names=("psycopg_binary-3.3.3.dist-info","scikit_learn-1.8.0.dist-info")
files={str(f.relative_to(p)):base64.b64encode(f.read_bytes()).decode()
       for d in names for f in (p/d/"sboms").glob("*")}
print(json.dumps(files))"""
    import base64

    data = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--read-only",
            "--network",
            "none",
            "--entrypoint",
            "python",
            IMAGE,
            "-c",
            code,
        ]
    )
    for name, value in json.loads(data).items():
        save(
            "installed/" + name,
            base64.b64decode(value),
            image_id=IMAGE,
            image_path="/app/.venv/lib/python3.13/site-packages/" + name,
        )
    metadata = json.loads(
        get(
            "pypi-psycopg-binary.json",
            "https://pypi.org/pypi/psycopg-binary/3.3.3/json",
        )
    )
    wheel = next(
        x
        for x in metadata["urls"]
        if x["filename"]
        == (
            "psycopg_binary-3.3.3-cp313-cp313-manylinux_2_27_aarch64."
            "manylinux_2_28_aarch64.whl"
        )
    )
    raw = get(wheel["filename"], wheel["url"], wheel["digests"]["sha256"])
    assert len(raw) == wheel["size"]
    with zipfile.ZipFile(BytesIO(raw)) as z:
        for r in list(records):
            if r["path"].startswith("installed/psycopg_binary"):
                assert (
                    hashlib.sha256(
                        z.read(r["path"].removeprefix("installed/"))
                    ).hexdigest()
                    == r["sha256"]
                )
    for path in (
        ".github/workflows/packages-bin.yml",
        ".github/workflows/build-and-cache-libpq.yml",
    ):
        get(
            "psycopg-publisher/" + path,
            f"https://raw.githubusercontent.com/psycopg/psycopg/{COMMIT}/{path}",
        )
    for suffix in ("", "/artifacts", "/logs"):
        get(
            "psycopg-publisher/run-22139268435"
            + (suffix.replace("/", "-") or "-metadata")
            + ".json",
            "https://api.github.com/repos/psycopg/psycopg/actions/runs/22139268435"
            + suffix,
        )
    get(
        "libxcrypt-4.1.1-6.el8.src.rpm",
        "https://repo.almalinux.org/vault/8.10/BaseOS/Source/Packages/libxcrypt-4.1.1-6.el8.src.rpm",
    )
    # Pin Alma build packaging, including patches and exact source lookaside hashes.
    for project, ref, kind in (
        ("libxcrypt", "imports/c8/libxcrypt-4.1.1-6.el8", "tag"),
        ("gcc", "6988efa6f931cad0cd7b4c809c3cd612d7538369", "commit"),
    ):
        for path in (f"SPECS/{project}.spec", f".{project}.metadata"):
            get(
                f"almalinux-{project}/" + path,
                f"https://git.almalinux.org/rpms/{project}/raw/{kind}/{ref}/{path}",
            )
    (out / "provenance.json").write_text(
        json.dumps(
            {
                "scope": (
                    "primary publisher and installed SBOM evidence; unsigned HTTPS "
                    "retrieval, not authenticated RPM provenance"
                ),
                "records": records,
                "failures": failures,
                "bytes_saved": total,
                "free_bytes_after": shutil.disk_usage(out).free,
            },
            indent=2,
        )
        + "\n"
    )
    print(
        json.dumps(
            {"files": len(records), "bytes": total, "failures": failures}, indent=2
        )
    )


if __name__ == "__main__":
    main()
