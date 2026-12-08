"""Bounded primary record collection; never install/build or fetch large blobs."""

import hashlib
import json
import pathlib
import shutil
import ssl
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
FLOOR = 5368709120
CAP = 128 * 1024 * 1024


def fetch(label, url):
    existing = ROOT / "requests.json"
    records = json.loads(existing.read_text()) if existing.exists() else []
    if any(r["label"] == label and r.get("status") == 200 for r in records):
        return
    free = shutil.disk_usage(ROOT).free
    if free < FLOOR + 2097152:
        print("DISK STOP", free)
        return
    req = urllib.request.Request(
        url, headers={"User-Agent": "Pesto-native-provenance/1"}
    )
    record = {"label": label, "url": url, "free_before": free}
    try:
        with urllib.request.urlopen(
            req,
            timeout=35,
            context=ssl.create_default_context(cafile="/etc/ssl/cert.pem"),
        ) as response:
            data = response.read(2097153)
            if len(data) > 2097152:
                raise ValueError("2 MiB bounded-record limit")
            total = sum(r.get("bytes", 0) for r in records)
            if (
                total + len(data) > CAP
                or shutil.disk_usage(ROOT).free - len(data) < FLOOR
            ):
                raise ValueError("budget/floor stop")
            (ROOT / label).write_bytes(data)
            record.update(
                status=response.status,
                bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
    except (urllib.error.URLError, ValueError, TimeoutError) as exc:
        record.update(error=str(exc), status=getattr(exc, "code", None))
    records.append(record)
    existing.write_text(json.dumps(records, indent=2) + "\n")
    print(record)


if __name__ == "__main__":
    import sys

    fetch(sys.argv[1], sys.argv[2])
