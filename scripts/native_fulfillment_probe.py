#!/usr/bin/env python3
"""Offline recipient replacement exercise against an existing image; no installs.

A fresh output copies only psycopg_binary and vendored DSOs. --verify-existing
reuses a prior overlay, independently rehashes originals in the reference image,
and reruns the real smoke without changing the image or original report.
Read-only root/binds, network none, synthetic strings only; no database/model.
"""

import argparse
import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

FLOOR = 5368709120
SITE = "/app/.venv/lib/python3.13/site-packages"
CRYPT = "psycopg_binary.libs/libcrypt-258f54d5.so.1.1.0"
MARKER = b'\nRECIPIENT_REPLACEMENT_MARKER = "pesto-offline-replacement-probe"\n'
PROBE = """import ctypes,hashlib,json
import psycopg,psycopg_binary
from pathlib import Path
from psycopg import pq
assert pq.__impl__ == "binary"
assert psycopg_binary.RECIPIENT_REPLACEMENT_MARKER == "pesto-offline-replacement-probe"
assert (pq.Escaping().escape_string(b"recipient's replacement")
        == b"recipient''s replacement")
lib=ctypes.CDLL("%s/%s")
lib.crypt.argtypes=[ctypes.c_char_p,ctypes.c_char_p]
lib.crypt.restype=ctypes.c_char_p
result=lib.crypt(b"synthetic-recipient-probe",b"$6$boundedprobe$")
assert result.startswith(b"$6$boundedprobe$")
paths=[Path(psycopg_binary.__file__),Path("%s/%s")]
files={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
maps=[s for s in Path("/proc/self/maps").read_text().splitlines()
      if any(x in s for x in ("psycopg_binary","libpq-","libcrypt-"))]
print(json.dumps({"implementation":pq.__impl__,"libpq_version":pq.version(),
 "marker":psycopg_binary.RECIPIENT_REPLACEMENT_MARKER,
 "escape_string_passed":True,"replacement_crypt_call_passed":True,
 "loaded_files":files,"native_maps":maps},indent=2))
""" % (SITE, CRYPT, SITE, CRYPT)


def run(args):
    result = subprocess.run(args, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace"))
    return result.stdout


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image", required=True, help="Exact inspected image sha256 ID"
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verify-existing", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image):
        parser.error("use the exact inspected image sha256 ID")
    if args.output.exists() != args.verify_existing:
        parser.error("fresh output required unless --verify-existing is set")
    if shutil.disk_usage(args.output.parent).free < FLOOR + 64000000:
        parser.error("insufficient free disk above the 5 GiB floor")
    base = ["docker", "run", "--rm", "--read-only", "--network", "none"]
    report_path = args.output / "replacement-result.json"
    if args.verify_existing:
        report = json.loads(report_path.read_text())
        if report["image_id"] != args.image:
            parser.error("prior report image mismatch")
        inventory = report["original_files"]
        paths = [r["path"] for r in inventory]
        for name in paths:
            if ".." in Path(name).parts or Path(name).is_absolute():
                raise ValueError("unsafe prior inventory path")
        code = """import json,hashlib
from pathlib import Path
p=Path(%r)
paths=%r
records=[]
for n in paths:
 f=(Path("/usr/lib/aarch64-linux-gnu/libcrypt.so.1")
    if n == "replacement-libcrypt.so.1" else p/n)
 records.append({"path":n,"size":f.stat().st_size,
                 "sha256":hashlib.sha256(f.read_bytes()).hexdigest()})
print(json.dumps(records))
""" % (SITE, paths)
        actual = json.loads(
            run(base + ["--entrypoint", "python", args.image, "-c", code])
        )
        if actual != inventory:
            raise ValueError("reference image files differ from recovered evidence")
        for record in inventory:
            path = args.output / record["path"]
            expected = record["sha256"]
            if record["path"] == CRYPT:
                expected = report["replacement_libcrypt_sha256"]
            elif record["path"] == "psycopg_binary/__init__.py":
                data = path.read_bytes()
                if (
                    not data.endswith(MARKER)
                    or hashlib.sha256(data[: -len(MARKER)]).hexdigest() != expected
                ):
                    raise ValueError(
                        "overlay Python modification is not the recorded marker"
                    )
                continue
            if sha256(path) != expected:
                raise ValueError("recovered overlay hash mismatch: " + str(path))
        original_hash = report["original_libcrypt_sha256"]
        replacement_hash = report["replacement_libcrypt_sha256"]
        if sha256(args.output / "replacement-libcrypt.so.1") != replacement_hash:
            raise ValueError("recovered replacement bytes changed")
    else:
        args.output.mkdir()
        exporter = (
            """import base64,json
from pathlib import Path
p=Path(%r)
a={}
for d in ("psycopg_binary","psycopg_binary.libs"):
 for f in sorted((p/d).rglob("*")):
  if f.is_file() and "__pycache__" not in f.parts:
   a[str(f.relative_to(p))]=base64.b64encode(f.read_bytes()).decode()
f=Path("/usr/lib/aarch64-linux-gnu/libcrypt.so.1")
a["replacement-libcrypt.so.1"]=base64.b64encode(f.read_bytes()).decode()
print(json.dumps(a))
"""
            % SITE
        )
        exported = json.loads(
            run(base + ["--entrypoint", "python", args.image, "-c", exporter])
        )
        inventory = []
        for name, value in exported.items():
            path = args.output / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(value)
            path.write_bytes(data)
            inventory.append(
                {
                    "path": name,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        init = args.output / "psycopg_binary/__init__.py"
        init.write_bytes(init.read_bytes() + MARKER)
        original = args.output / CRYPT
        original_hash = sha256(original)
        shutil.copyfile(args.output / "replacement-libcrypt.so.1", original)
        replacement_hash = sha256(original)
    assert replacement_hash != original_hash
    mounts = []
    for name in ("psycopg_binary", "psycopg_binary.libs"):
        mounts += [
            "--mount",
            f"type=bind,src={args.output.resolve() / name},dst={SITE}/{name},readonly",
        ]
    result = json.loads(
        run(
            base
            + mounts
            + [
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "PSYCOPG_IMPL=binary",
                "--entrypoint",
                "/app/.venv/bin/python",
                args.image,
                "-c",
                PROBE,
            ]
        )
    )
    assert result["loaded_files"][f"{SITE}/{CRYPT}"] == replacement_hash
    if args.verify_existing:
        report = {
            "image_id": args.image,
            "scope": (
                "Recovered original image/overlay hashes independently verified, "
                "actual offline smoke rerun; no native rebuild or "
                "database/application acceptance"
            ),
            "original_report_sha256": sha256(report_path),
            "original_files_verified": len(inventory),
            "result": result,
            "free_bytes_after": shutil.disk_usage(args.output).free,
        }
        destination = args.output / "recovered-verification.json"
    else:
        report = {
            "image_id": args.image,
            "scope": (
                "Modified LGPL Python package overlay plus different Debian "
                "libcrypt at the hashed wheel dependency pathname; import, binary "
                "escape and crypt smoke only; no database/native rebuild or "
                "full application test"
            ),
            "original_files": inventory,
            "original_libcrypt_sha256": original_hash,
            "replacement_libcrypt_sha256": replacement_hash,
            "result": result,
            "free_bytes_after": shutil.disk_usage(args.output).free,
        }
        destination = args.output / "replacement-result.json"
    destination.write_text(json.dumps(report, indent=2) + "\n")
    assert report["free_bytes_after"] >= FLOOR
    print(
        json.dumps(
            {
                "report": str(destination),
                "report_sha256": sha256(destination),
                "free_bytes_after": report["free_bytes_after"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
