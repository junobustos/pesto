"""Native host helpers. No network, database, or model download."""

from __future__ import annotations

import io
import tarfile

import pytest

from scripts import native_host


def test_platform_assets_cover_macos_and_linux_x86(monkeypatch):
    monkeypatch.setattr(native_host.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(native_host.platform, "machine", lambda: "arm64")
    assert native_host.platform_key() == ("Darwin", "arm64")
    assert native_host.PG_ASSETS[("Darwin", "arm64")][0].endswith("apple-darwin.tar.gz")
    monkeypatch.setattr(native_host.platform, "system", lambda: "Linux")
    monkeypatch.setattr(native_host.platform, "machine", lambda: "x86_64")
    assert native_host.platform_key() == ("Linux", "x86_64")
    assert ("Linux", "x86_64") in native_host.PYTHON_ASSETS
    assert ("Linux", "x86_64") in native_host.LLAMA_ASSETS


def test_unsupported_windows_is_rejected(monkeypatch):
    monkeypatch.setattr(native_host.platform, "system", lambda: "Windows")
    with pytest.raises(ValueError, match="macOS and Linux"):
        native_host.platform_key()


def test_data_dir_honors_override(tmp_path, monkeypatch):
    monkeypatch.setenv("PESTO_NATIVE_HOME", str(tmp_path / "pesto-home"))
    assert native_host.data_dir() == tmp_path / "pesto-home"


def test_safe_extract_rejects_parent_paths(tmp_path):
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        info = tarfile.TarInfo("../escape.txt")
        payload = b"nope"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    with pytest.raises(ValueError, match="Unsafe archive"):
        native_host.safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


def test_safe_extract_writes_a_normal_file(tmp_path):
    archive = tmp_path / "ok.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        info = tarfile.TarInfo("pgsql/bin/postgres")
        payload = b"postgres"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    dest = tmp_path / "out"
    native_host.safe_extract(archive, dest)
    assert (dest / "pgsql/bin/postgres").read_bytes() == b"postgres"


def test_status_reports_absent_without_runtime(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PESTO_NATIVE_HOME", str(tmp_path))
    monkeypatch.setattr(native_host, "health_ok", lambda _url: False)
    assert native_host.status() == 0
    assert capsys.readouterr().out.strip() == "absent"


def test_download_rejects_checksum_mismatch(tmp_path, monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _n=-1):
            return b""

    class FakeOpener:
        def open(self, _request, timeout=0):
            path = tmp_path / "payload.bin"
            path.write_bytes(b"abc")
            return path.open("rb")

    monkeypatch.setattr(
        native_host.urllib.request, "build_opener", lambda *_a, **_k: FakeOpener()
    )
    dest = tmp_path / "asset.bin"
    with pytest.raises(ValueError, match="Checksum mismatch"):
        native_host.download("https://example.test/asset.bin", dest, "0" * 64)
    assert not dest.exists()


def test_source_root_finds_the_repository():
    root = native_host.source_root()
    assert (root / "pesto_server").is_dir()
    assert (root / "alembic.ini").is_file()
