"""Checks for the llama.cpp runtime helper's file and release validation."""

import errno
import hashlib
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "llama_cpp_helper", Path("scripts/llama_cpp.py")
)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def test_selects_cpu_asset_without_cuda():
    assets = [
        {"name": "llama-b1-bin-ubuntu-cuda-x64.tar.gz"},
        {"name": "llama-b1-bin-ubuntu-x64.tar.gz"},
    ]
    assert helper.select_cpu_asset(assets, "Linux", "x86_64") == assets[1]
    with pytest.raises(ValueError):
        helper.select_cpu_asset(assets, "Linux", "arm64")


def test_digest_match_mismatch_and_missing(tmp_path):
    path = tmp_path / "asset"
    path.write_bytes(b"synthetic")
    helper.verify_digest(path, "sha256:" + hashlib.sha256(b"synthetic").hexdigest())
    with pytest.raises(ValueError):
        helper.verify_digest(path, "sha256:" + "0" * 64)
    with pytest.raises(ValueError):
        helper.verify_digest(path, None)


def test_gguf_magic(tmp_path):
    path = tmp_path / "model.gguf"
    path.write_bytes(b"GGUFsynthetic")
    helper.verify_gguf(path)
    path.write_bytes(b"nope")
    with pytest.raises(ValueError):
        helper.verify_gguf(path)


def test_fetch_verifies_before_publishing(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace

    class Response(io.BytesIO):
        status = 200
        headers = {}

    monkeypatch.setattr(
        helper.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(
            open=lambda *args, **kwargs: Response(b"GGUFsynthetic")
        ),
    )
    digest = hashlib.sha256(b"GGUFsynthetic").hexdigest()
    path, got = helper.fetch_model("https://example.test/model.gguf", tmp_path, digest)
    assert path.read_bytes() == b"GGUFsynthetic"
    assert got == digest
    with pytest.raises(ValueError):
        helper.fetch_model("http://example.test/model.gguf", tmp_path)


def test_bad_model_is_removed_and_disk_space_checked(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace

    class Response(io.BytesIO):
        status = 200
        headers = {"Content-Length": "4"}

    monkeypatch.setattr(
        helper.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *args, **kwargs: Response(b"nope")),
    )
    with pytest.raises(ValueError, match="GGUF"):
        helper.fetch_model("https://example.test/bad.gguf", tmp_path)
    assert not (tmp_path / "bad.gguf.part").exists()
    monkeypatch.setattr(helper.shutil, "disk_usage", lambda _: SimpleNamespace(free=2))
    with pytest.raises(ValueError, match="disk"):
        helper.fetch_model("https://example.test/bad.gguf", tmp_path)


@pytest.fixture
def runtime(monkeypatch):

    monkeypatch.syspath_prepend(str(Path("scripts").resolve()))
    import llama_runtime

    return llama_runtime


def test_env_native_and_docker(runtime, tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(runtime, "state_file", lambda: tmp_path / "state.json")
    (tmp_path / "state.json").write_text(
        json.dumps({"port": 8081, "alias": "my-model"})
    )
    assert "http://127.0.0.1:8081/v1" in runtime.environment(False)
    assert "http://host.docker.internal:8081/v1" in runtime.environment(True)
    assert "PESTO_LLM_MODEL=my-model" in runtime.environment(False)


def test_no_implicit_sudo(runtime, tmp_path, monkeypatch):
    from types import SimpleNamespace

    calls = []
    monkeypatch.setattr(runtime, "run_checked", lambda cmd: calls.append(cmd))
    args = SimpleNamespace(
        prefix=tmp_path / "install", method="apt", allow_sudo=False, version="b1"
    )
    with pytest.raises(ValueError, match="allow-sudo"):
        runtime.install(args)
    assert calls == []


def test_serve_refuses_pesto_and_busy_ports(runtime, tmp_path, monkeypatch):
    from types import SimpleNamespace

    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUFtest")
    args = SimpleNamespace(
        model=model,
        alias="model",
        port=8080,
        ctx=4096,
        threads=2,
        host="127.0.0.1",
        prefix=None,
    )
    with pytest.raises(ValueError, match="Port"):
        runtime.serve(args)
    args.port = 8081
    monkeypatch.setattr(runtime, "port_free", lambda *args: False)
    with pytest.raises(ValueError, match="busy"):
        runtime.serve(args)


def test_release_archive_rejects_links_and_traversal(runtime, tmp_path):
    import io
    import tarfile

    for name, is_link in [("../escape", False), ("link", True)]:
        archive = tmp_path / ("link.tgz" if is_link else "path.tgz")
        with tarfile.open(archive, "w:gz") as tf:
            info = tarfile.TarInfo(name)
            if is_link:
                info.type = tarfile.SYMTYPE
                info.linkname = "outside"
                tf.addfile(info)
            else:
                info.size = 1
                tf.addfile(info, io.BytesIO(b"x"))
        with pytest.raises(ValueError, match="Unsafe"):
            runtime.safe_extract(archive, tmp_path / "output")


def test_serve_uses_argument_list_and_writes_state(runtime, tmp_path, monkeypatch):
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace

    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUFtest")
    state = tmp_path / "state.json"
    monkeypatch.setattr(runtime, "state_file", lambda: state)
    monkeypatch.setattr(runtime, "port_free", lambda *args: True)
    monkeypatch.setattr(runtime, "hardware", lambda *args: None)
    monkeypatch.setattr(runtime, "find_server", lambda *args: "/usr/bin/llama-server")
    monkeypatch.setattr(
        runtime, "process_identity", lambda pid: ("llama-server", "synthetic start")
    )
    calls = []

    def popen(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(pid=4321, poll=lambda: None)

    monkeypatch.setattr(runtime.subprocess, "Popen", popen)
    monkeypatch.setattr(
        runtime.urllib.request,
        "urlopen",
        lambda *a, **kw: nullcontext(SimpleNamespace(status=200)),
    )
    args = SimpleNamespace(
        model=model,
        alias="example",
        port=8081,
        ctx=4096,
        threads=2,
        host="127.0.0.1",
        prefix=None,
    )
    runtime.serve(args)
    command, kwargs = calls[0]
    assert isinstance(command, list)
    assert command[command.index("--alias") + 1] == "example"
    assert command[command.index("--port") + 1] == "8081"
    assert "shell" not in kwargs
    assert isinstance(kwargs["stdout"], int)
    assert kwargs["stderr"] == kwargs["stdout"]
    assert (tmp_path / "llama-server.log").stat().st_mode & 0o777 == 0o600
    assert json.loads(state.read_text())["pid"] == 4321
    assert state.stat().st_mode & 0o777 == 0o600


def test_live_model_evals_remain_opt_in(monkeypatch):
    import os
    import subprocess
    import sys

    env = os.environ.copy()
    for name in ("PESTO_LLM_BASE_URL", "PESTO_LLM_MODEL", "PESTO_RUN_LLM_EVALS"):
        env.pop(name, None)
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/unit/llm/test_local_client_integration.py",
            "tests/unit/document/test_splitter_eval.py",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "3 skipped" in result.stdout


def test_pid_reuse_is_not_treated_as_managed_process(runtime, monkeypatch):
    state = {"pid": 42, "started": "original start"}
    monkeypatch.setattr(runtime, "alive", lambda pid: True)
    monkeypatch.setattr(
        runtime, "process_identity", lambda pid: ("llama-server", "different start")
    )
    assert not runtime.matches_process(state)


def test_check_probes_structured_output_and_reports_server_timing(
    runtime, monkeypatch, capsys
):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["response_format"]["type"] == "json_schema"
            output = json.dumps(
                {
                    "choices": [{"message": {"content": '{"message":"ok"}'}}],
                    "timings": {"predicted_per_second": 12.5},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        runtime,
        "read_state",
        lambda: {"host": "127.0.0.1", "port": server.server_port, "alias": "fixture"},
    )
    try:
        runtime.check()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    assert "12.5 tokens/second" in capsys.readouterr().out


@pytest.mark.parametrize("error_number", [errno.EPERM, errno.EXDEV])
def test_fetch_link_fallback_is_exclusive(tmp_path, monkeypatch, error_number):
    import io
    from types import SimpleNamespace

    class Response(io.BytesIO):
        status = 200
        headers = {}

    monkeypatch.setattr(
        helper.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *a, **kw: Response(b"GGUFsample")),
    )
    monkeypatch.setattr(
        helper.os,
        "link",
        lambda *args: (_ for _ in ()).throw(OSError(error_number, "unsupported")),
    )
    final, _ = helper.fetch_model("https://example.test/model.gguf", tmp_path)
    assert final.read_bytes() == b"GGUFsample"
    final.unlink()

    def collision(source, destination):
        Path(destination).write_bytes(b"existing")
        raise OSError(error_number, "unsupported")

    monkeypatch.setattr(helper.os, "link", collision)
    with pytest.raises(ValueError, match="already exists"):
        helper.fetch_model("https://example.test/model.gguf", tmp_path)
    assert final.read_bytes() == b"existing"


@pytest.mark.parametrize("system,package", [("Linux", "apt"), ("Darwin", "brew")])
def test_auto_install_falls_back_in_order_after_sigill(
    runtime, tmp_path, monkeypatch, capsys, system, package
):
    from types import SimpleNamespace

    calls = []
    monkeypatch.setattr(runtime.platform, "system", lambda: system)

    def release(version, destination):
        calls.append("release")
        destination.mkdir()
        (destination / "partial").write_text("incomplete")
        raise RuntimeError("unsupported CPU instructions (SIGILL)")

    def package_fail(command):
        calls.append(package)
        raise OSError("not available")

    def source(version, destination, jobs):
        calls.append("source")
        destination.mkdir()
        (destination / "llama-server").write_text("synthetic")

    monkeypatch.setattr(runtime, "install_release", release)
    monkeypatch.setattr(runtime, "run_checked", package_fail)
    monkeypatch.setattr(runtime, "install_source", source)
    args = SimpleNamespace(
        prefix=tmp_path / "install",
        method="auto",
        allow_sudo=True,
        version="b12676",
        force=False,
        jobs=2,
    )
    runtime.install(args)
    assert calls == ["release", package, "source"]
    assert "SIGILL" in capsys.readouterr().err
    assert (args.prefix / "llama-server").is_file()


def test_source_build_tag_cpu_flags_and_bounded_jobs(runtime, tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(runtime, "available_memory_bytes", lambda: 5 * 1024**3)
    monkeypatch.setattr(runtime.os, "cpu_count", lambda: 16)

    def fake_run(command):
        commands.append(command)
        if command[:2] == ["cmake", "--build"]:
            out = Path(command[2]) / "bin"
            out.mkdir(parents=True)
            (out / "llama-server").write_text("synthetic")

    monkeypatch.setattr(runtime, "run_checked", fake_run)
    runtime.install_source("b12676", tmp_path / "install")
    assert commands[0][commands[0].index("--branch") + 1] == "b12676"
    assert {"-DGGML_NATIVE=ON", "-DGGML_CUDA=OFF", "-DGGML_METAL=OFF"} <= set(
        commands[1]
    )
    assert commands[2][-2:] == ["-j", "2"]
    assert runtime.source_jobs(3) == 3
    with pytest.raises(ValueError, match="positive"):
        runtime.source_jobs(0)


def test_force_install_replaces_only_after_success(runtime, tmp_path, monkeypatch):
    from types import SimpleNamespace

    prefix = tmp_path / "install"
    prefix.mkdir()
    original = prefix / "server"
    original.write_text("original")
    args = SimpleNamespace(
        prefix=prefix,
        method="release",
        version="b1",
        allow_sudo=False,
        force=False,
        jobs=None,
    )
    with pytest.raises(ValueError, match="--force"):
        runtime.install(args)
    args.force = True

    def failed(version, target):
        target.mkdir()
        (target / "partial").write_text("incomplete")
        raise ValueError("broken build")

    monkeypatch.setattr(runtime, "install_release", failed)
    with pytest.raises(ValueError, match="broken build"):
        runtime.install(args)
    assert original.read_text() == "original"

    def success(version, target):
        target.mkdir()
        (target / "server").write_text("replacement")

    monkeypatch.setattr(runtime, "install_release", success)
    runtime.install(args)
    assert original.read_text() == "replacement"
    assert not list(tmp_path.glob(".install.backup-*"))


def test_hardware_warns_for_low_total_and_large_model(
    runtime, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(runtime.sys, "platform", "test-platform")
    sizes = {
        "SC_PAGE_SIZE": 1024,
        "SC_PHYS_PAGES": 6 * 1024**2,
        "SC_AVPHYS_PAGES": 4 * 1024**2,
    }
    monkeypatch.setattr(runtime.os, "sysconf", lambda key: sizes[key])
    model = tmp_path / "sample.gguf"
    with model.open("wb") as stream:
        stream.truncate(3 * 1024**3)
    runtime.hardware(model)
    error = capsys.readouterr().err
    assert "less than 8 GiB" in error
    assert "60% of available RAM" in error


def test_python_version_guard_reports_detected_version():
    import ast
    import subprocess
    import sys

    script = Path("scripts/llama_cpp.py")
    ast.parse(script.read_text(), feature_version=(3, 8))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy, sys; sys.version_info=(3,8,0); "
            "runpy.run_path('scripts/llama_cpp.py',run_name='__main__')",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "Python 3.10 or newer is required (found 3.8)" in result.stderr


def test_release_sigill_is_detected_from_version_check(runtime, tmp_path, monkeypatch):
    import io
    import json
    import signal
    import tarfile
    from types import SimpleNamespace

    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w:gz") as archive:
        entry = tarfile.TarInfo("llama-server")
        entry.mode = 0o755
        entry.size = 1
        archive.addfile(entry, io.BytesIO(b"x"))
    payload = content.getvalue()
    asset = {
        "name": "llama-b1-bin-ubuntu-x64.tar.gz",
        "browser_download_url": "https://example.test/release",
        "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
    }
    replies = iter([json.dumps({"assets": [asset]}).encode(), payload])
    monkeypatch.setattr(
        runtime.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *a, **kw: io.BytesIO(next(replies))),
    )
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runtime.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        runtime.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=-signal.SIGILL),
    )
    with pytest.raises(RuntimeError, match="SIGILL"):
        runtime.install_release("b1", tmp_path / "install")
    assert not (tmp_path / "install").exists()


def test_force_publish_restores_original_if_rename_fails(
    runtime, tmp_path, monkeypatch
):
    original = tmp_path / "install"
    original.mkdir()
    (original / "server").write_text("old")
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "server").write_text("new")
    rename = runtime.os.rename

    def fail_publish(source, destination):
        if source == staged:
            raise OSError("synthetic failure")
        return rename(source, destination)

    monkeypatch.setattr(runtime.os, "rename", fail_publish)
    with pytest.raises(OSError, match="synthetic"):
        runtime.publish_install(staged, original, True)
    assert (original / "server").read_text() == "old"


def test_auto_falls_back_after_actual_release_sigill(
    runtime, tmp_path, monkeypatch, capsys
):
    import io
    import json
    import signal
    import tarfile
    from types import SimpleNamespace

    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w:gz") as archive:
        entry = tarfile.TarInfo("llama-server")
        entry.mode = 0o755
        entry.size = 1
        archive.addfile(entry, io.BytesIO(b"x"))
    payload = content.getvalue()
    asset = {
        "name": "llama-b1-bin-ubuntu-x64.tar.gz",
        "browser_download_url": "https://example.test/release",
        "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
    }
    replies = iter([json.dumps({"assets": [asset]}).encode(), payload])
    monkeypatch.setattr(
        runtime.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *a, **kw: io.BytesIO(next(replies))),
    )
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runtime.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        runtime.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=-signal.SIGILL),
    )
    package_commands = []
    monkeypatch.setattr(
        runtime, "run_checked", lambda command: package_commands.append(command)
    )
    args = SimpleNamespace(
        prefix=tmp_path / "install",
        method="auto",
        allow_sudo=True,
        version="b1",
        force=False,
        jobs=None,
    )
    runtime.install(args)
    assert package_commands == [["sudo", "apt", "install", "llama.cpp-tools"]]
    assert "SIGILL" in capsys.readouterr().err
    assert not args.prefix.exists()
