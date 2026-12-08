"""Reject unsafe wiki archives before parsing their contents."""

import io
import stat
import tarfile
import zipfile

import pytest
from fastapi import HTTPException

from pesto_server.wiki_archive import extract_archive


def test_rejects_zip_traversal_and_symlink(tmp_path):
    for name, mode in [("../escape", 0), ("link", stat.S_IFLNK | 0o777)]:
        archive_path = tmp_path / "payload.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = mode << 16
            archive.writestr(item, "target")
        with pytest.raises(HTTPException) as exc:
            extract_archive(archive_path, tmp_path / "out", 1024)
        assert exc.value.status_code == 422


def test_rejects_tar_hardlink(tmp_path):
    path = tmp_path / "payload.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        item = tarfile.TarInfo("hardlink")
        item.type = tarfile.LNKTYPE
        item.linkname = "target"
        archive.addfile(item)
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, tmp_path / "out", 1024)
    assert exc.value.status_code == 422


def test_rejects_uncompressed_size_over_limit(tmp_path):
    path = tmp_path / "payload.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        item = tarfile.TarInfo("data")
        item.size = 100
        archive.addfile(item, io.BytesIO(b"x" * 100))
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, tmp_path / "out", 99)
    assert exc.value.status_code == 413


async def test_middleware_rejects_declared_size_before_reading(monkeypatch):
    from pesto_server.wiki_archive import WikiBodyLimitMiddleware

    monkeypatch.setenv("PESTO_MAX_WIKI_ARCHIVE_BYTES", "1")
    sent = []

    async def app(scope, receive, send):
        pytest.fail("oversized request must not reach the application")

    async def receive():
        pytest.fail("oversized request must not be read")

    async def send(message):
        sent.append(message)

    await WikiBodyLimitMiddleware(app)(
        {
            "type": "http",
            "path": "/wiki/import",
            "headers": [(b"content-length", b"1048578")],
        },
        receive,
        send,
    )
    assert sent[0]["status"] == 413


def test_rejects_file_count_over_limit(tmp_path, monkeypatch):
    import pesto_server.wiki_archive as wiki_archive

    monkeypatch.setattr(wiki_archive, "MAX_FILES", 1)
    path = tmp_path / "many.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("first.md", "a")
        archive.writestr("second.md", "b")
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, tmp_path / "out", 1024)
    assert exc.value.status_code == 413


def test_rejects_absolute_tar_path(tmp_path):
    path = tmp_path / "absolute.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("/absolute.md")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, tmp_path / "out", 1024)
    assert exc.value.status_code == 422


def test_tar_accepts_standard_relative_root_entries(tmp_path):
    path = tmp_path / "standard.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        root = tarfile.TarInfo(".")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        note = tarfile.TarInfo("./note.md")
        note.size = 1
        archive.addfile(note, io.BytesIO(b"x"))
    out = tmp_path / "out"
    out.mkdir()
    extract_archive(path, out, 1024)
    assert (out / "note.md").read_bytes() == b"x"


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE])
def test_rejects_tar_links_and_devices(tmp_path, kind):
    path = tmp_path / "special.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        item = tarfile.TarInfo("special")
        item.type = kind
        item.linkname = "target"
        archive.addfile(item)
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, tmp_path / "out", 1024)
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    "names",
    [
        ("same.md", "same.md"),
        ("Note.md", "note.md"),
        ("normal.md", "C:/escape.md"),
        ("normal.md", "dir\\escape.md"),
    ],
)
def test_rejects_duplicate_case_variant_and_windows_paths(tmp_path, names):
    path = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, "synthetic")
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, out, 1024)
    assert exc.value.status_code == 422


def test_rejects_zip_understating_uncompressed_size(tmp_path):
    import struct

    path = tmp_path / "understated.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("note.md", b"synthetic-content")
    data = bytearray(path.read_bytes())
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, local + 22, 1)
    struct.pack_into("<I", data, central + 24, 1)
    path.write_bytes(data)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, out, 1024)
    assert exc.value.status_code == 422


def test_rejects_large_gzip_stream_with_small_tar_entries(tmp_path):
    import gzip

    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w") as archive:
        item = tarfile.TarInfo("small.md")
        item.size = 1
        archive.addfile(item, io.BytesIO(b"x"))
    path = tmp_path / "inflated.tar.gz"
    path.write_bytes(gzip.compress(tar.getvalue() + b"\0" * (2 * 1024 * 1024)))
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(HTTPException) as exc:
        extract_archive(path, out, 1024)
    assert exc.value.status_code == 413
