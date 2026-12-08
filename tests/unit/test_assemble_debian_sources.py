"""Offline tests for bounded, authenticated Debian source delivery."""

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/assemble_debian_sources.py"


class SourceSidecarTests(unittest.TestCase):
    def load(self):
        self.assertTrue(SCRIPT.exists(), "source assembler is not implemented")
        spec = importlib.util.spec_from_file_location("assembler", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_identity_preserves_epoch_rejects_masked_and_paths(self):
        m = self.load()
        self.assertEqual(
            m.identity("zlib", "1:1.3.dfsg+really1.3.1-1+deb13u1"),
            ("zlib", "1:1.3.dfsg+really1.3.1-1+deb13u1"),
        )
        for name, version in [
            ("ncurses", "6.5+202****0216-2"),
            ("../zlib", "1.3"),
            ("zlib", "1/2"),
            ("zlib", " 1.3"),
            ("zlib", "1:bad:1"),
        ]:
            with self.assertRaises(ValueError):
                m.identity(name, version)

    def test_dsc_exact_identity_checksum_contract(self):
        m = self.load()
        data = (
            "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
            "Format: 3.0 (quilt)\nSource: zlib\nVersion: 1:1.3-1\n"
            "Checksums-Sha256:\n " + "a" * 64 + " 12 zlib_1.3.orig.tar.xz\n"
            "-----BEGIN PGP SIGNATURE-----\nignored\n"
        ).encode()
        fields = m.control(data)
        self.assertEqual(
            m.checksums(fields),
            [{"filename": "zlib_1.3.orig.tar.xz", "sha256": "a" * 64, "size": 12}],
        )
        m.match_dsc(data, "zlib", "1:1.3-1", m.checksums(fields))
        with self.assertRaises(ValueError):
            m.match_dsc(data, "zlib", "1.3-1", m.checksums(fields))
        with self.assertRaises(ValueError):
            m.match_dsc(data, "zlib", "1:1.3-1", [])
        for text in ["Source: zlib\nSource: other\n", " stray\n", "bad\n"]:
            with self.assertRaises(ValueError):
                m.control(text.encode())
        with self.assertRaises(ValueError):
            m.checksums({"Checksums-Sha256": "a" * 64 + " 12 ../escape"})

    def test_file_verification_stream_bounds_and_floor(self):
        import hashlib
        import io
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "source.tar.xz"
            expected = {
                "filename": target.name,
                "size": 3,
                "sha256": hashlib.sha256(b"abc").hexdigest(),
            }
            m.store_stream(io.BytesIO(b"abc"), target, expected, floor=0)
            m.verify_file(target, expected)
            for content in [b"ab", b"abcd", b"bad"]:
                target.unlink(missing_ok=True)
                with self.assertRaises(ValueError):
                    m.store_stream(io.BytesIO(content), target, expected, floor=0)
                self.assertFalse(target.exists())
                self.assertFalse(target.with_suffix(target.suffix + ".part").exists())
            with self.assertRaises(OSError):
                m.store_stream(io.BytesIO(b"abc"), target, expected, floor=2**100)
            with self.assertRaises(ValueError):
                m.https_url("http://deb.debian.org/source.tar")
            with self.assertRaises(ValueError):
                m.https_url("https://user:password@example.org/file")

    def test_atomic_writers_preserve_unowned_partials(self):
        import hashlib
        import io
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / "tree"
            tree.mkdir()
            (tree / "file").write_bytes(b"abc")
            expected = {"size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}
            for operation in ("download", "archive"):
                with self.subTest(operation=operation):
                    target = root / (operation + ".tar")
                    partial = target.with_suffix(".tar.part")
                    partial.write_bytes(b"someone else's work")
                    try:
                        if operation == "download":
                            m.store_stream(
                                io.BytesIO(b"abc"), target, expected, floor=0
                            )
                        else:
                            m.build_tar(tree, target, floor=0)
                    except FileExistsError:
                        pass
                    self.assertTrue(partial.exists(), "deleted an unowned partial")
                    self.assertEqual(partial.read_bytes(), b"someone else's work")
                    self.assertTrue(target.is_file())
            self.assertEqual(
                {p.name for p in root.iterdir()},
                {
                    "tree",
                    "download.tar",
                    "download.tar.part",
                    "archive.tar",
                    "archive.tar.part",
                },
            )

    def test_diff_line_expansion_is_bounded(self):
        import gzip
        import tempfile

        m = self.load()
        m.MAX_DIFF_LINE_BYTES = 64
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.diff.gz"
            path.write_bytes(
                gzip.compress(
                    b"+++ pkg/debian/rules\n+++ pkg/debian/changelog\n" + b"x" * 65
                )
            )
            with self.assertRaisesRegex(ValueError, "diff line.*limit"):
                m.inspect_packaging([path], "1.0")

    def test_diff_aggregate_expansion_is_bounded_across_artifacts(self):
        import gzip
        import tempfile

        m = self.load()
        m.MAX_DIFF_BYTES = 100
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"part{i}.diff.gz" for i in range(2)]
            content = b"+++ pkg/debian/rules\n+++ pkg/debian/changelog\n" + b"x\n" * 10
            for path in paths:
                path.write_bytes(gzip.compress(content))
            with self.assertRaisesRegex(ValueError, "diff expansion.*limit"):
                m.inspect_packaging(paths, "1.0")

    def write_packaging_tar(self, path, extra=()):
        import io
        import tarfile

        with tarfile.open(path, "w:gz") as archive:
            for name, data in [
                ("debian/rules", b"rules"),
                ("debian/changelog", b"changelog"),
                *extra,
            ]:
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))

    def test_tar_member_limit_is_aggregate_across_artifacts(self):
        import tempfile

        m = self.load()
        m.MAX_TAR_MEMBERS = 3
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"part{i}.tar.gz" for i in range(2)]
            for path in paths:
                self.write_packaging_tar(path)
            with self.assertRaisesRegex(ValueError, "tar member.*limit"):
                m.inspect_packaging(paths, "3.0 (native)")

    def test_tar_expansion_limit_is_aggregate_across_artifacts(self):
        import tempfile

        m = self.load()
        m.MAX_TAR_BYTES = 15_000
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"part{i}.tar.gz" for i in range(2)]
            for path in paths:
                self.write_packaging_tar(path)
            with self.assertRaisesRegex(ValueError, "tar expansion.*limit"):
                m.inspect_packaging(paths, "3.0 (native)")

    def test_tar_extension_metadata_is_bounded_before_parser_allocation(self):
        import io
        import tarfile
        import tempfile

        m = self.load()
        m.MAX_TAR_METADATA_BYTES = 128
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.tar.gz"
            for kind in (
                tarfile.GNUTYPE_LONGNAME,
                tarfile.GNUTYPE_LONGLINK,
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
                tarfile.SOLARIS_XHDTYPE,
            ):
                with self.subTest(kind=kind):
                    with tarfile.open(path, "w:gz") as archive:
                        data = b"x" * 256 + b"\0"
                        if kind in (
                            tarfile.XHDTYPE,
                            tarfile.XGLTYPE,
                            tarfile.SOLARIS_XHDTYPE,
                        ):
                            data = b"269 comment=" + b"x" * 256 + b"\n"
                        header = tarfile.TarInfo("metadata")
                        header.type = kind
                        header.size = len(data)
                        archive.addfile(header, io.BytesIO(data))
                        for name in ("upstream", "debian/rules", "debian/changelog"):
                            archive.addfile(tarfile.TarInfo(name))
                    with self.assertRaisesRegex(ValueError, "tar metadata.*limit"):
                        m.inspect_packaging([path], "3.0 (native)")

    def test_required_packaging_files_reject_symlinks_and_hardlinks(self):
        import tarfile
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.tar.gz"
            for required in ("debian/rules", "debian/changelog"):
                for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    for target in ("/external/missing", "../../outside", "missing"):
                        with self.subTest(required=required, kind=kind, target=target):
                            with tarfile.open(path, "w:gz") as archive:
                                for name in ("debian/rules", "debian/changelog"):
                                    entry = tarfile.TarInfo(name)
                                    if name == required:
                                        entry.type = kind
                                        entry.linkname = target
                                    archive.addfile(entry)
                            with self.assertRaisesRegex(ValueError, "regular"):
                                m.inspect_packaging([path], "3.0 (native)")

    def test_sparse_tar_metadata_is_rejected_without_parsing(self):
        import io
        import tarfile
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.tar.gz"
            for kind in ("old-gnu", "pax-1.0"):
                with self.subTest(kind=kind):
                    with tarfile.open(path, "w:gz") as archive:
                        entry = tarfile.TarInfo("upstream")
                        data = b""
                        if kind == "old-gnu":
                            entry.type = tarfile.GNUTYPE_SPARSE
                        else:
                            entry.pax_headers = {
                                "GNU.sparse.major": "1",
                                "GNU.sparse.minor": "0",
                                "GNU.sparse.name": "upstream",
                                "GNU.sparse.realsize": "0",
                            }
                            data = b"0\n".ljust(512, b"\0")
                        entry.size = len(data)
                        archive.addfile(entry, io.BytesIO(data))
                        for name in ("debian/rules", "debian/changelog"):
                            archive.addfile(tarfile.TarInfo(name))
                    with self.assertRaisesRegex(ValueError, "unsupported sparse"):
                        m.inspect_packaging([path], "3.0 (native)")

    def test_tar_extension_nesting_is_bounded(self):
        import io
        import tarfile
        import tempfile

        m = self.load()
        m.MAX_TAR_EXTENSION_DEPTH = 4
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                for _ in range(5):
                    entry = tarfile.TarInfo("longname")
                    entry.type = tarfile.GNUTYPE_LONGNAME
                    entry.size = 9
                    archive.addfile(entry, io.BytesIO(b"upstream\0"))
                for name in ("upstream", "debian/rules", "debian/changelog"):
                    archive.addfile(tarfile.TarInfo(name))
            with self.assertRaisesRegex(ValueError, "tar extension depth.*limit"):
                m.inspect_packaging([path], "3.0 (native)")

    def test_authentication_rejects_unsigned_release(self):
        import shutil
        import tempfile

        m = self.load()
        if not shutil.which("gpgv"):
            self.skipTest("gpgv unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "InRelease").write_text(
                "SHA256:\n " + "a" * 64 + " 3 main/source/Sources.xz\n"
            )
            (root / "Sources.xz").write_bytes(b"abc")
            keyring = root / "keyring.gpg"
            keyring.write_bytes(b"")
            with self.assertRaises(ValueError):
                m.authenticate_release(root, keyring)

    def test_exact_signed_source_record_binding(self):
        m = self.load()
        row = {
            "Package": "zlib",
            "Version": "1:1.3-1",
            "Directory": "pool/main/z/zlib",
            "Checksums-Sha256": "a" * 64
            + " 3 zlib_1.3-1.dsc\n"
            + "b" * 64
            + " 12 zlib_1.3.orig.tar.xz",
        }
        result = m.source_record(row, "https://deb.debian.org/debian")
        self.assertEqual(result["version"], "1:1.3-1")
        self.assertEqual(result["dsc"]["sha256"], "a" * 64)
        self.assertEqual(result["artifacts"][0]["size"], 12)
        m.bind_plan(result, result)
        wrong = dict(result, version="1.3-1")
        with self.assertRaises(ValueError):
            m.bind_plan(wrong, result)
        wrong = dict(result, artifacts=[])
        with self.assertRaises(ValueError):
            m.bind_plan(wrong, result)
        for key, value in [("Version", "1.3***"), ("Directory", "../escape")]:
            with self.assertRaises(ValueError):
                m.source_record(
                    dict(row, **{key: value}), "https://deb.debian.org/debian"
                )

    def test_assembly_deduplicates_verified_files_into_exact_version_trees(self):
        import hashlib
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            cache.mkdir()
            metadata = root / "metadata"
            metadata.mkdir()
            archive = {
                "filename": "zlib_1.3.orig.tar.xz",
                "size": 3,
                "sha256": hashlib.sha256(b"abc").hexdigest(),
                "url": "https://invalid.example/artifact",
            }
            dsc_data = (
                "Format: 3.0 (quilt)\nSource: zlib\nVersion: 1:1.3-1\n"
                "Checksums-Sha256:\n "
                + archive["sha256"]
                + " 3 "
                + archive["filename"]
                + "\n"
            ).encode()
            dsc = {
                "filename": "zlib_1.3-1.dsc",
                "size": len(dsc_data),
                "sha256": hashlib.sha256(dsc_data).hexdigest(),
            }
            (metadata / dsc["filename"]).write_bytes(dsc_data)
            (cache / (archive["sha256"] + "-3")).write_bytes(b"abc")
            package = {
                "name": "zlib",
                "version": "1:1.3-1",
                "dsc": dsc,
                "artifacts": [archive],
            }
            out = root / "tree"
            index = m.assemble_tree([package], metadata, out, cache, floor=0)
            target = out / "sources/zlib/1:1.3-1" / archive["filename"]
            self.assertEqual(target.read_bytes(), b"abc")
            self.assertEqual(len(index), 2)
            self.assertEqual(
                (out / "sources/zlib/1:1.3-1" / dsc["filename"]).read_bytes(), dsc_data
            )
            with self.assertRaises(ValueError):
                m.assemble_tree([package], metadata, out, cache, floor=0)

    def test_deterministic_sidecar_tar_is_verified_without_extraction(self):
        import os
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / "tree"
            tree.mkdir()
            (tree / "sample").mkdir()
            (tree / "sample/file").write_bytes(b"retained source")
            first, second = root / "first.tar", root / "second.tar"
            self.assertEqual(
                m.main(
                    [
                        "archive",
                        "--tree",
                        str(tree),
                        "--output",
                        str(first),
                        "--floor-bytes",
                        "0",
                    ]
                ),
                0,
            )
            os.utime(tree / "sample/file", (123, 456))
            (tree / "sample/file").chmod(0o600)
            m.build_tar(tree, second, floor=0)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(m.verify_tar(first, tree)["files"], 1)
            (tree / "sample/file").write_bytes(b"tampered source")
            with self.assertRaises(ValueError):
                m.verify_tar(first, tree)
            (tree / "symlink").symlink_to(tree / "sample/file")
            with self.assertRaises(ValueError):
                m.build_tar(tree, root / "unsafe.tar", floor=0)
            self.assertFalse((root / "unsafe.tar").exists())

    def test_source_packaging_patch_series_is_complete_without_extraction(self):
        import io
        import tarfile
        import tempfile

        m = self.load()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.debian.tar.gz"

            def write(entries):
                with tarfile.open(path, "w:gz") as archive:
                    for name, data in entries.items():
                        info = tarfile.TarInfo(name)
                        info.size = len(data)
                        archive.addfile(info, io.BytesIO(data))

            files = {
                "debian/rules": b"#!/usr/bin/make -f\n",
                "debian/changelog": b"exact version\n",
                "debian/patches/series": b"fix.patch -p1 # comment\n",
                "debian/patches/fix.patch": b"--- old\n+++ new\n",
            }
            files["upstream/tests/debian/patches/series"] = (
                b"nonexistent-test-fixture.patch\n"
            )
            signature = Path(directory) / "example.orig.tar.gz.asc"
            signature.write_bytes(b"-----BEGIN PGP SIGNATURE-----\nfixture\n")
            write(files)
            report = m.inspect_packaging([path, signature], "3.0 (quilt)")
            self.assertEqual(report["patches"], 1)
            self.assertTrue(report["build_rules_present"])
            del files["debian/patches/fix.patch"]
            write(files)
            with self.assertRaises(ValueError):
                m.inspect_packaging([path], "3.0 (quilt)")


if __name__ == "__main__":
    unittest.main()
