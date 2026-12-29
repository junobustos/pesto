#!/usr/bin/env python3
"""Prepare and run a local Pesto host without Docker.

The desktop app calls this helper. It downloads a private Postgres, pgvector,
CPython, and llama.cpp into the user's Pesto data directory, then starts the
same server the Docker host runs. Data never leaves the machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PG_VERSION = "17.6.0"
PGVECTOR_VERSION = "0.8.1"
PGVECTOR_SHA256 = "a9094dfb85ccdde3cbb295f1086d4c71a20db1d26bf1d6c39f07a7d164033eb4"
PYTHON_RELEASE = "20261215"
PYTHON_VERSION = "3.13.18"
LLAMA_VERSION = "b12676"
HOST_PORT = 18080
PG_PORT = 55432
LLM_PORT = 18081
MODEL_ALIAS = "qwen2.5:3b"
MODEL_URL = (
    "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/"
    "qwen2.5-3b-instruct-q4_k_m.gguf"
)
MODEL_SHA256 = "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d"

PG_ASSETS = {
    ("Darwin", "arm64"): (
        f"postgresql-{PG_VERSION}-aarch64-apple-darwin.tar.gz",
        "4d39534c9359ce04a6b1781111579e425d95c7ae2c8abe3ddfd6808b6ad19a5b",
    ),
    ("Darwin", "x86_64"): (
        f"postgresql-{PG_VERSION}-x86_64-apple-darwin.tar.gz",
        "3ec4c5e8887d21e3cb7e899a27a0d64811feda90b946c2571a457d00dd8ee752",
    ),
    ("Linux", "x86_64"): (
        f"postgresql-{PG_VERSION}-x86_64-unknown-linux-gnu.tar.gz",
        "19dbf09f0fc33255ff7596fc3ceb7696647286dd15fdf60f3f65c583aae6ad5d",
    ),
    ("Linux", "aarch64"): (
        f"postgresql-{PG_VERSION}-aarch64-unknown-linux-gnu.tar.gz",
        "44d80c0760fec27c4e2df62ae198ab73067fde8aefe4990e29217e56b38964d3",
    ),
}
PYTHON_ASSETS = {
    ("Darwin", "arm64"): (
        f"cpython-{PYTHON_VERSION}+{PYTHON_RELEASE}-aarch64-apple-darwin-install_only_stripped.tar.gz",
        "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8",
    ),
    ("Darwin", "x86_64"): (
        f"cpython-{PYTHON_VERSION}+{PYTHON_RELEASE}-x86_64-apple-darwin-install_only_stripped.tar.gz",
        "f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0",
    ),
    ("Linux", "x86_64"): (
        f"cpython-{PYTHON_VERSION}+{PYTHON_RELEASE}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
        "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
    ),
}
LLAMA_ASSETS = {
    ("Darwin", "arm64"): (
        f"llama-{LLAMA_VERSION}-bin-macos-arm64.tar.gz",
        "a222d1ba06a3f0215fa7d22f372af6ba74c5b4cfca5f6b2aa6974c7b63017b59",
    ),
    ("Darwin", "x86_64"): (
        f"llama-{LLAMA_VERSION}-bin-macos-x64.tar.gz",
        "10f36c786606e874f7440a87b48716dbd19f4bc6670e7dcd005e43c61977e6ef",
    ),
    ("Linux", "x86_64"): (
        f"llama-{LLAMA_VERSION}-bin-ubuntu-x64.tar.gz",
        "c65369a8574d096d90c593fef0e77a1ba2abfdfa7e7e9426bbf8939781ef8a07",
    ),
    ("Linux", "aarch64"): (
        f"llama-{LLAMA_VERSION}-bin-ubuntu-arm64.tar.gz",
        "05707ec03e09e83a4e5bde447adf7e59280035eeeced28dbe167e716bd432f04",
    ),
}


class HTTPSOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise ValueError("Only HTTPS redirects are allowed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def say(message: str) -> None:
    print(message, flush=True)


def machine() -> str:
    name = platform.machine().lower()
    if name in {"arm64", "aarch64"}:
        return "arm64" if platform.system() == "Darwin" else "aarch64"
    if name in {"x86_64", "amd64"}:
        return "x86_64"
    raise ValueError(f"Unsupported architecture: {platform.machine()}")


def platform_key() -> tuple[str, str]:
    system = platform.system()
    if system not in {"Darwin", "Linux"}:
        raise ValueError("The native host currently supports macOS and Linux")
    return system, machine()


def data_dir() -> Path:
    override = os.environ.get("PESTO_NATIVE_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Pesto"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "pesto"


def runtime_dir() -> Path:
    return data_dir() / "native" / "runtime"


def state_path() -> Path:
    return data_dir() / "native" / "state.json"


def key_path() -> Path:
    override = os.environ.get("PESTO_HOST_KEY_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config/pesto/host-api-key"


def source_root() -> Path:
    override = os.environ.get("PESTO_NATIVE_SOURCE")
    if override:
        return Path(override).expanduser()
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (parent / "pesto_server").is_dir() and (parent / "alembic.ini").is_file():
            return parent
    raise FileNotFoundError("Pesto source is missing")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path, expected: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and sha256_file(dest) == expected:
        return
    opener = urllib.request.build_opener(HTTPSOnlyRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "pesto-native-host"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with opener.open(request, timeout=120) as response, tmp.open("wb") as out:
        shutil.copyfileobj(response, out)
    actual = sha256_file(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"Checksum mismatch for {dest.name}")
    tmp.replace(dest)


def safe_extract(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tf:
        for item in tf.getmembers():
            path = Path(item.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unsafe archive entry")
            if not (item.isfile() or item.isdir() or item.issym()):
                continue
            target = dest / item.name
            if item.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if item.issym():
                if target.exists() or target.is_symlink():
                    target.unlink()
                target.symlink_to(item.linkname)
                continue
            source = tf.extractfile(item)
            if source is None:
                raise ValueError("Invalid archive")
            with source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(item.mode & 0o755)


def find_one(root: Path, name: str) -> Path:
    matches = [path for path in root.rglob(name) if path.is_file()]
    if len(matches) != 1:
        raise FileNotFoundError(f"Expected one {name} under {root}")
    return matches[0]


def postgres_home() -> Path:
    return runtime_dir() / "pgsql"


def python_bin() -> Path:
    return runtime_dir() / "python" / "bin" / "python3"


def venv_python() -> Path:
    return runtime_dir() / "venv" / "bin" / "python"


def llama_bin() -> Path:
    return find_one(runtime_dir() / "llama", "llama-server")


def model_path() -> Path:
    return data_dir() / "native" / "models" / "qwen2.5-3b-instruct-q4_k_m.gguf"


def pgdata() -> Path:
    return data_dir() / "native" / "pgdata"


def write_state(payload: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def read_state() -> dict:
    path = state_path()
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def health_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return 200 <= response.status < 300 and b"ok" in response.read()
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def install_postgres() -> None:
    marker = postgres_home() / "bin" / "postgres"
    vector = postgres_home() / "share" / "extension" / "vector.control"
    if marker.is_file() and vector.is_file():
        return
    say("Downloading the local database.")
    asset, digest = PG_ASSETS[platform_key()]
    cache = data_dir() / "native" / "cache" / asset
    download(
        f"https://github.com/theseus-rs/postgresql-binaries/releases/download/{PG_VERSION}/{asset}",
        cache,
        digest,
    )
    with tempfile.TemporaryDirectory(prefix="pesto-pg-") as temp:
        unpacked = Path(temp)
        safe_extract(cache, unpacked)
        extracted = next(path for path in unpacked.iterdir() if path.is_dir())
        if postgres_home().exists():
            shutil.rmtree(postgres_home())
        shutil.copytree(extracted, postgres_home(), symlinks=True)
    install_pgvector()


def install_pgvector() -> None:
    control = postgres_home() / "share" / "extension" / "vector.control"
    if control.is_file():
        return
    say("Adding search support to the local database.")
    bundled = os.environ.get("PESTO_NATIVE_PGVECTOR")
    if bundled:
        src = Path(bundled)
        lib = src / "vector.so"
        if not lib.is_file():
            lib = src / "vector.dylib"
        if lib.is_file() and (src / "vector.control").is_file():
            shutil.copy2(lib, postgres_home() / "lib" / lib.name)
            ext = postgres_home() / "share" / "extension"
            ext.mkdir(parents=True, exist_ok=True)
            for item in src.glob("vector*"):
                if item.is_file():
                    shutil.copy2(item, ext / item.name)
            return
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    pg_config = postgres_home() / "bin" / "pg_config"
    if not compiler or not pg_config.is_file():
        raise RuntimeError(
            "This copy of Pesto cannot finish database setup. Reinstall the app."
        )
    cache = data_dir() / "native" / "cache" / f"pgvector-{PGVECTOR_VERSION}.tar.gz"
    download(
        f"https://github.com/pgvector/pgvector/archive/refs/tags/v{PGVECTOR_VERSION}.tar.gz",
        cache,
        PGVECTOR_SHA256,
    )
    with tempfile.TemporaryDirectory(prefix="pesto-pgvector-") as temp:
        unpacked = Path(temp)
        safe_extract(cache, unpacked)
        src = next(path for path in unpacked.iterdir() if path.is_dir())
        env = os.environ.copy()
        env["PG_CONFIG"] = str(pg_config)
        subprocess.run(["make", "-C", str(src)], check=True, env=env)
        subprocess.run(["make", "-C", str(src), "install"], check=True, env=env)


def install_python() -> None:
    if python_bin().is_file():
        return
    say("Downloading the Pesto runtime.")
    key = platform_key()
    if key not in PYTHON_ASSETS:
        raise ValueError("No Python runtime is available for this computer")
    asset, digest = PYTHON_ASSETS[key]
    cache = data_dir() / "native" / "cache" / asset
    download(
        "https://github.com/astral-sh/python-build-standalone/releases/download/"
        f"{PYTHON_RELEASE}/{asset}",
        cache,
        digest,
    )
    dest = runtime_dir() / "python"
    if dest.exists():
        shutil.rmtree(dest)
    with tempfile.TemporaryDirectory(prefix="pesto-py-") as temp:
        unpacked = Path(temp)
        safe_extract(cache, unpacked)
        extracted = next(path for path in unpacked.iterdir() if path.is_dir())
        shutil.copytree(extracted, dest, symlinks=True)


def install_packages() -> None:
    marker = runtime_dir() / "venv" / ".pesto-ready"
    source = source_root()
    stamp = sha256_file(source / "pyproject.toml")
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == stamp:
        return
    say("Installing Pesto. The first setup can take several minutes.")
    venv = runtime_dir() / "venv"
    if not venv_python().is_file():
        subprocess.run([str(python_bin()), "-m", "venv", str(venv)], check=True)
    pip = [str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check"]
    if sys.platform == "darwin":
        subprocess.run(pip + ["torch==2.10.0"], check=True)
    else:
        subprocess.run(
            pip
            + [
                "torch==2.10.0+cpu",
                "--index-url",
                "https://download.pytorch.org/whl/cpu",
            ],
            check=True,
        )
    extras = f"{source}[server,cli,documents]"
    subprocess.run(pip + [extras], check=True)
    marker.write_text(stamp + "\n", encoding="utf-8")


def install_llama() -> None:
    llama_root = runtime_dir() / "llama"
    try:
        if llama_root.exists():
            llama_bin()
            return
    except FileNotFoundError:
        pass
    say("Downloading the local model helper.")
    asset, digest = LLAMA_ASSETS[platform_key()]
    cache = data_dir() / "native" / "cache" / asset
    download(
        f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_VERSION}/{asset}",
        cache,
        digest,
    )
    if llama_root.exists():
        shutil.rmtree(llama_root)
    llama_root.mkdir(parents=True)
    safe_extract(cache, llama_root)
    llama_bin()


def install_model() -> None:
    if os.environ.get("PESTO_NATIVE_SKIP_MODEL") == "1":
        return
    path = model_path()
    if path.is_file() and sha256_file(path) == MODEL_SHA256:
        return
    say("Downloading the local model. The first download is large.")
    download(MODEL_URL, path, MODEL_SHA256)
    with path.open("rb") as stream:
        if stream.read(4) != b"GGUF":
            raise ValueError("The downloaded model is not a GGUF file")


def prepare() -> None:
    data_dir().mkdir(parents=True, exist_ok=True)
    runtime_dir().mkdir(parents=True, exist_ok=True)
    install_postgres()
    install_python()
    install_packages()
    install_llama()
    install_model()
    say("Pesto is installed on this computer.")


def pg_env() -> dict[str, str]:
    env = os.environ.copy()
    lib = str(postgres_home() / "lib")
    env["PATH"] = f"{postgres_home() / 'bin'}{os.pathsep}{env.get('PATH', '')}"
    if sys.platform == "darwin":
        env["DYLD_LIBRARY_PATH"] = lib + os.pathsep + env.get("DYLD_LIBRARY_PATH", "")
    else:
        env["LD_LIBRARY_PATH"] = lib + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    return env


def start_postgres() -> None:
    if port_open(PG_PORT):
        return
    pgdata().parent.mkdir(parents=True, exist_ok=True)
    initdb = postgres_home() / "bin" / "initdb"
    pg_ctl = postgres_home() / "bin" / "pg_ctl"
    if not (pgdata() / "PG_VERSION").is_file():
        subprocess.run(
            [
                str(initdb),
                "-D",
                str(pgdata()),
                "-L",
                str(postgres_home() / "share"),
                "--auth=trust",
                "--username=pesto",
                "--encoding=UTF8",
                "--locale=C",
            ],
            check=True,
            env=pg_env(),
        )
    log = data_dir() / "native" / "postgres.log"
    subprocess.run(
        [
            str(pg_ctl),
            "-D",
            str(pgdata()),
            "-l",
            str(log),
            "-o",
            (
                f"-p {PG_PORT} -c listen_addresses=127.0.0.1 "
                f"-c unix_socket_directories={pgdata()}"
            ),
            "start",
        ],
        check=True,
        env=pg_env(),
    )
    psql = postgres_home() / "bin" / "psql"
    exists = subprocess.run(
        [
            str(psql),
            "-h",
            "127.0.0.1",
            "-p",
            str(PG_PORT),
            "-U",
            "pesto",
            "-d",
            "postgres",
            "-tAc",
            "SELECT 1 FROM pg_database WHERE datname='pesto'",
        ],
        check=True,
        env=pg_env(),
        capture_output=True,
        text=True,
    )
    if exists.stdout.strip() != "1":
        subprocess.run(
            [
                str(psql),
                "-h",
                "127.0.0.1",
                "-p",
                str(PG_PORT),
                "-U",
                "pesto",
                "-d",
                "postgres",
                "-c",
                "CREATE DATABASE pesto",
            ],
            check=True,
            env=pg_env(),
        )


def start_llm() -> int | None:
    if os.environ.get("PESTO_NATIVE_LLM_BASE_URL"):
        return None
    if os.environ.get("PESTO_NATIVE_SKIP_MODEL") == "1":
        return None
    if health_ok(f"http://127.0.0.1:{LLM_PORT}/health"):
        state = read_state()
        return state.get("llm_pid")
    log = data_dir() / "native" / "llama.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    handle = log.open("ab")
    proc = subprocess.Popen(
        [
            str(llama_bin()),
            "--model",
            str(model_path()),
            "--host",
            "127.0.0.1",
            "--port",
            str(LLM_PORT),
            "--alias",
            MODEL_ALIAS,
            "--ctx-size",
            "4096",
        ],
        stdout=handle,
        stderr=handle,
        start_new_session=True,
    )
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("The local model did not start")
        if health_ok(f"http://127.0.0.1:{LLM_PORT}/health"):
            return proc.pid
        time.sleep(0.5)
    raise RuntimeError("The local model did not become ready")


def server_env() -> dict[str, str]:
    env = os.environ.copy()
    source = source_root()
    env["PYTHONPATH"] = f"{source / 'src'}{os.pathsep}{source}"
    env["PESTO_DATABASE_URL"] = f"postgresql://pesto@127.0.0.1:{PG_PORT}/pesto"
    env["DATABASE_URL"] = env["PESTO_DATABASE_URL"]
    env["PESTO_LLM_PROVIDER"] = "local"
    env["PESTO_LLM_BASE_URL"] = os.environ.get(
        "PESTO_NATIVE_LLM_BASE_URL", f"http://127.0.0.1:{LLM_PORT}/v1"
    )
    env["PESTO_LLM_MODEL"] = os.environ.get("PESTO_NATIVE_LLM_MODEL", MODEL_ALIAS)
    env["PESTO_LLM_TIMEOUT"] = os.environ.get("PESTO_LLM_TIMEOUT", "300")
    env["HF_HOME"] = str(data_dir() / "native" / "hf")
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["HOST"] = "127.0.0.1"
    env["PORT"] = str(HOST_PORT)
    return env


def start_server() -> int:
    if health_ok(f"http://127.0.0.1:{HOST_PORT}/health"):
        state = read_state()
        pid = int(state.get("server_pid") or 0)
        return pid
    log = data_dir() / "native" / "server.log"
    handle = log.open("ab")
    proc = subprocess.Popen(
        [
            str(venv_python()),
            "-m",
            "uvicorn",
            "pesto_server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(HOST_PORT),
        ],
        cwd=str(source_root()),
        env=server_env(),
        stdout=handle,
        stderr=handle,
        start_new_session=True,
    )
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("Pesto did not start")
        if health_ok(f"http://127.0.0.1:{HOST_PORT}/health"):
            return proc.pid
        time.sleep(0.5)
    raise RuntimeError("Pesto did not become ready")


def ensure_key() -> None:
    path = key_path()
    if path.is_file() and path.read_text(encoding="utf-8").strip().startswith("lk_"):
        return
    say("Creating a key for this computer.")
    result = subprocess.run(
        [
            str(venv_python()),
            str(source_root() / "scripts/create_api_key.py"),
            "local",
            "host",
        ],
        cwd=str(source_root()),
        env=server_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    key = ""
    for line in result.stdout.splitlines():
        if line.startswith("API Key: "):
            key = line.split(" ", 2)[2].strip()
    if not key.startswith("lk_"):
        raise RuntimeError("Pesto did not create a key")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key + "\n", encoding="utf-8")
    path.chmod(0o600)


def start() -> None:
    if not (postgres_home() / "bin" / "postgres").is_file():
        prepare()
    say("Starting Pesto.")
    start_postgres()
    llm_pid = start_llm()
    server_pid = start_server()
    ensure_key()
    write_state(
        {
            "server_pid": server_pid,
            "llm_pid": llm_pid,
            "port": HOST_PORT,
            "url": f"http://127.0.0.1:{HOST_PORT}",
        }
    )
    say("The host is ready.")


def stop_pid(pid: int | None) -> None:
    if not pid or not pid_alive(pid):
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
    for _ in range(20):
        if not pid_alive(pid):
            return
        time.sleep(0.2)
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            return


def stop() -> None:
    state = read_state()
    stop_pid(state.get("server_pid"))
    stop_pid(state.get("llm_pid"))
    pg_ctl = postgres_home() / "bin" / "pg_ctl"
    if pg_ctl.is_file() and (pgdata() / "PG_VERSION").is_file():
        subprocess.run(
            [str(pg_ctl), "-D", str(pgdata()), "stop", "-m", "fast"],
            env=pg_env(),
            check=False,
        )
    write_state({})
    say("Pesto is stopped.")


def status() -> int:
    running = health_ok(f"http://127.0.0.1:{HOST_PORT}/health")
    installed = (postgres_home() / "bin" / "postgres").is_file()
    if running:
        say("running")
        return 0
    if installed:
        say("stopped")
        return 0
    say("absent")
    return 0


def reset() -> None:
    stop()
    native = data_dir() / "native"
    if native.exists():
        shutil.rmtree(native)
    key = key_path()
    if key.is_file():
        key.unlink()
    say("Pesto was removed from this computer.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("prepare", "start", "stop", "status", "reset"),
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            prepare()
        elif args.command == "start":
            start()
        elif args.command == "stop":
            stop()
        elif args.command == "status":
            return status()
        elif args.command == "reset":
            reset()
        return 0
    except Exception as exc:
        print(f"native host: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
