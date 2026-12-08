"""Offline regression tests for bounded source acquisition; no network/install."""

import hashlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = (
    Path(__file__).resolve().parents[3] / "scripts/acquire_native_source_materials.py"
)
SPEC = importlib.util.spec_from_file_location("native_source_acquisition", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class Response(io.BytesIO):
    def __init__(self, body=b"source", size=None):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body) if size is None else size)}
        self.url = (
            "https://example.invalid/archive?temporary=not-a-real-credential#part"
        )


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)
        self.acquisition = MODULE.Acquisition(self.output)

    def test_unsafe_paths_and_unindexed_files(self):
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.acquisition.get("../outside", "https://example.invalid")
        (self.output / "exists").write_bytes(b"unindexed")
        with self.assertRaisesRegex(ValueError, "unindexed"):
            self.acquisition.get("exists", "https://example.invalid")

    def test_head_rejects_oversize_before_get(self):
        with patch.object(
            MODULE.urllib.request, "urlopen", return_value=Response(size=MODULE.CAP + 1)
        ) as request:
            with self.assertRaisesRegex(ValueError, "HEAD size"):
                self.acquisition.get("archive", "https://example.invalid", archive=True)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0].method, "HEAD")
        self.assertFalse((self.output / "archive").exists())

    def test_head_checks_disk_floor(self):
        disk = type("Disk", (), {"free": MODULE.FLOOR})()
        with (
            patch.object(MODULE.urllib.request, "urlopen", return_value=Response()),
            patch.object(MODULE.shutil, "disk_usage", return_value=disk),
            self.assertRaisesRegex(ValueError, "floor"),
        ):
            self.acquisition.get("archive", "https://example.invalid", archive=True)
        self.assertFalse((self.output / "archive").exists())

    def test_checksum_mismatch_removes_partial_output(self):
        with (
            patch.object(MODULE.urllib.request, "urlopen", return_value=Response()),
            self.assertRaisesRegex(ValueError, "checksum"),
        ):
            self.acquisition.get(
                "archive", "https://example.invalid", expected="0" * 64
            )
        self.assertFalse((self.output / "archive").exists())
        self.assertEqual(self.acquisition.records, [])

    def test_failed_download_still_counts_transfer_budget(self):
        with (
            patch.object(MODULE, "TOTAL_CAP", 3),
            patch.object(MODULE.urllib.request, "urlopen", return_value=Response()),
            self.assertRaisesRegex(ValueError, "cap"),
        ):
            self.acquisition.get("archive", "https://example.invalid")
        self.assertEqual(self.acquisition.transferred, 4)
        self.assertFalse((self.output / "archive").exists())

    def test_verified_resume_and_redirect_redaction(self):
        expected = hashlib.sha256(b"source").hexdigest()
        with patch.object(MODULE.urllib.request, "urlopen", return_value=Response()):
            self.acquisition.get(
                "archive", "https://example.invalid", expected=expected
            )
        manifest = json.loads((self.output / "provenance.json").read_text())
        self.assertEqual(
            manifest["records"][0]["final_url"], "https://example.invalid/archive"
        )
        resumed = MODULE.Acquisition(self.output)
        with patch.object(MODULE.urllib.request, "urlopen") as request:
            resumed.get("archive", "https://example.invalid", expected=expected)
        request.assert_not_called()
        (self.output / "archive").write_bytes(b"tamper")
        with self.assertRaisesRegex(ValueError, "changed"):
            MODULE.Acquisition(self.output)

    def test_resume_rejects_wrong_request_identity(self):
        with patch.object(MODULE.urllib.request, "urlopen", return_value=Response()):
            self.acquisition.get("archive", "https://example.invalid")
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.acquisition.get("archive", "https://other.invalid")


if __name__ == "__main__":
    unittest.main()
