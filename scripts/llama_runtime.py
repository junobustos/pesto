"""Local llama.cpp installation and process management (standard library only)."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from llama_cpp import (
    HTTPSOnlyRedirect,
    select_cpu_asset,
    verify_digest,
    verify_gguf,
)


def data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/pesto"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "pesto"


def state_file() -> Path:
    root = (
        Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "pesto"
    )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root / "llama-server.json"


def safe_extract(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        for item in members:
            path = Path(item.name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or not (item.isfile() or item.isdir())
            ):
                raise ValueError("Unsafe release archive entry")
        # Avoid extractall's link handling and never overwrite an existing file.
        for item in members:
            target = dest / item.name
            if item.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tf.extractfile(item)
                if source is None:
                    raise ValueError("Invalid release archive")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(item.mode & 0o755)


def run_checked(args: list[str], **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def install_release(version: str, prefix: Path) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", version):
        raise ValueError("Invalid release version")
    opener = urllib.request.build_opener(HTTPSOnlyRedirect())
    request = urllib.request.Request(
        f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{version}",
        headers={
            "User-Agent": "pesto-llama-cpp",
            "Accept": "application/vnd.github+json",
        },
    )
    with opener.open(request, timeout=30) as response:
        release = json.load(response)
    asset = select_cpu_asset(release["assets"], platform.system(), platform.machine())
    url = asset.get("browser_download_url", "")
    if not url.startswith("https://"):
        raise ValueError("Release asset URL must use HTTPS")
    with tempfile.TemporaryDirectory(prefix="pesto-llama-") as temp:
        root = Path(temp)
        package = root / "release.tar.gz"
        with (
            opener.open(
                urllib.request.Request(url, headers={"User-Agent": "pesto-llama-cpp"}),
                timeout=120,
            ) as response,
            package.open("wb") as output,
        ):
            shutil.copyfileobj(response, output)
        verify_digest(package, asset.get("digest"))
        unpacked = root / "unpacked"
        unpacked.mkdir()
        safe_extract(package, unpacked)
        candidates = list(unpacked.rglob("llama-server"))
        if len(candidates) != 1:
            raise ValueError("Release did not contain one llama-server")
        candidate = candidates[0]
        # Test CPU compatibility before installing. SIGILL commonly means no AVX2.
        result = subprocess.run(
            [str(candidate), "--version"], capture_output=True, timeout=30
        )
        if (
            result.returncode == -signal.SIGILL
            or result.returncode == 128 + signal.SIGILL
        ):
            raise RuntimeError(
                "Prebuilt server uses unsupported CPU instructions (SIGILL)"
            )
        if result.returncode:
            raise RuntimeError("Prebuilt server failed its version check")
        if prefix.exists():
            raise ValueError(f"Installation directory already exists: {prefix}")
        prefix.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(unpacked, prefix)
        print(f"Installed release in {prefix}")


def available_memory_bytes() -> int:
    """Available memory for sizing a source build, with a conservative fallback."""
    try:
        if sys.platform.startswith("linux"):
            match = re.search(
                r"^MemAvailable:\s*(\d+)",
                Path("/proc/meminfo").read_text(),
                re.MULTILINE,
            )
            if match:
                return int(match.group(1)) * 1024
        if sys.platform == "darwin":
            vm = subprocess.check_output(["vm_stat"], text=True)
            pages = sum(
                int(match.group(1))
                for label in ("Pages free", "Pages inactive", "Pages speculative")
                if (match := re.search(rf"^{label}:\s*(\d+)", vm, re.MULTILINE))
            )
            if pages:
                return pages * os.sysconf("SC_PAGE_SIZE")
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return 2 * 1024**3


def source_jobs(override: int | None = None) -> int:
    if override is not None:
        if override < 1:
            raise ValueError("--jobs must be positive")
        return override
    return max(1, min(os.cpu_count() or 1, available_memory_bytes() // (2 * 1024**3)))


def install_source(version: str, prefix: Path, jobs: int | None = None) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", version):
        raise ValueError("Invalid source tag")
    if prefix.exists():
        raise ValueError(f"Installation directory already exists: {prefix}")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pesto-llama-source-") as temp:
        source = Path(temp) / "source"
        run_checked(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                version,
                "https://github.com/ggml-org/llama.cpp.git",
                str(source),
            ]
        )
        run_checked(
            [
                "cmake",
                "-S",
                str(source),
                "-B",
                str(source / "build"),
                "-DGGML_NATIVE=ON",
                "-DGGML_CUDA=OFF",
                "-DGGML_METAL=OFF",
            ]
        )
        run_checked(
            [
                "cmake",
                "--build",
                str(source / "build"),
                "--target",
                "llama-server",
                "-j",
                str(source_jobs(jobs)),
            ]
        )
        prefix.mkdir()
        shutil.copytree(source / "build" / "bin", prefix / "bin")
    print(f"Built CPU server in {prefix}")


def publish_install(staged: Path, prefix: Path, force: bool) -> None:
    if prefix.is_symlink():
        raise ValueError("Installation prefix cannot be a symlink")
    if not prefix.exists():
        os.rename(staged, prefix)
        return
    if not force:
        raise ValueError(
            f"Installation already exists: {prefix}; use --force to replace it"
        )
    # Keep the backup outside the temporary build directory so even a failed
    # rollback cannot delete the original installation during cleanup.
    backup = prefix.parent / ("." + prefix.name + ".backup-" + os.urandom(8).hex())
    os.rename(prefix, backup)
    try:
        os.rename(staged, prefix)
    except BaseException:
        try:
            os.rename(backup, prefix)
        except OSError as exc:
            raise RuntimeError(f"Previous installation preserved at {backup}") from exc
        raise
    try:
        if backup.is_dir():
            shutil.rmtree(backup)
        else:
            backup.unlink()
    except OSError:
        print(f"Previous installation remains at {backup}", file=sys.stderr)


def install(args) -> None:
    prefix = (args.prefix or data_dir() / "llama.cpp").expanduser()
    force = getattr(args, "force", False)
    jobs = getattr(args, "jobs", None)
    if prefix.is_symlink():
        raise ValueError("Installation prefix cannot be a symlink")
    if prefix.exists() and not force:
        raise ValueError(
            f"Installation already exists: {prefix}; use --force to replace it"
        )
    if jobs is not None:
        source_jobs(jobs)
    package = (
        "apt"
        if platform.system() == "Linux"
        else "brew"
        if platform.system() == "Darwin"
        else None
    )
    methods = ["release", package, "source"] if args.method == "auto" else [args.method]
    errors = []
    prefix.parent.mkdir(parents=True, exist_ok=True)
    for method in filter(None, methods):
        print(f"Trying {method} installation…", flush=True)
        try:
            if method in ("release", "source"):
                # Build each attempt beside the destination; publish only on success.
                with tempfile.TemporaryDirectory(
                    prefix=".pesto-llama-", dir=prefix.parent
                ) as temp:
                    work = Path(temp)
                    staged = work / "install"
                    if method == "release":
                        install_release(args.version, staged)
                    else:
                        install_source(args.version, staged, jobs)
                    publish_install(staged, prefix, force)
                print(f"Installed llama-server in {prefix}")
            elif method == "apt":
                if prefix.exists():
                    raise ValueError(
                        "A package install cannot replace "
                        "the existing private installation"
                    )
                if not args.allow_sudo:
                    print(
                        "To install the system package, run: "
                        "sudo apt install llama.cpp-tools",
                        file=sys.stderr,
                    )
                    if args.method == "apt":
                        raise ValueError(
                            "Package installation requires --allow-sudo "
                            "or a manual command"
                        )
                    continue
                run_checked(["sudo", "apt", "install", "llama.cpp-tools"])
            elif method == "brew":
                if prefix.exists():
                    raise ValueError(
                        "A package install cannot replace "
                        "the existing private installation"
                    )
                run_checked(["brew", "install", "llama.cpp"])
            return
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            if args.method != "auto":
                raise
            errors.append(f"{method}: {exc}")
            print(f"{method} failed ({exc}); trying the next method", file=sys.stderr)
    raise RuntimeError("No installation method succeeded: " + "; ".join(errors))


def find_server(prefix: Path | None) -> str:
    root = prefix or data_dir() / "llama.cpp"
    candidates = list(root.rglob("llama-server")) if root.exists() else []
    if len(candidates) == 1:
        return str(candidates[0])
    found = shutil.which("llama-server")
    if not found:
        raise ValueError("llama-server not found; run install first")
    return found


def port_free(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
        return True
    except OSError:
        return False


def hardware(model: Path | None = None) -> None:
    flags = ""
    if sys.platform.startswith("linux"):
        flags = Path("/proc/cpuinfo").read_text(errors="replace").lower()
    elif sys.platform == "darwin":
        flags = subprocess.run(
            ["sysctl", "-a"], capture_output=True, text=True, check=False
        ).stdout.lower()

    def flag_state(flag):
        present = re.search(r"(?<![a-z0-9_])" + flag + r"(?![a-z0-9_])", flags)
        return f"{flag}={'yes' if present else 'no/unknown'}"

    print("CPU flags: " + ", ".join(map(flag_state, ("avx", "avx2", "avx512f"))))
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        if sys.platform == "darwin":
            total = int(
                subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True)
            )
            vm = subprocess.check_output(["vm_stat"], text=True)
            available_pages = 0
            for label in ("Pages free", "Pages inactive", "Pages speculative"):
                match = re.search(rf"^{label}:\s*(\d+)", vm, re.MULTILINE)
                if match:
                    available_pages += int(match.group(1))
            available = available_pages * page
            if not available:
                raise ValueError("Cannot determine available RAM")
        else:
            total = os.sysconf("SC_PHYS_PAGES") * page
            available = os.sysconf("SC_AVPHYS_PAGES") * page
        print(
            f"RAM: {total / 1024**3:.1f} GiB total, "
            f"{available / 1024**3:.1f} GiB available"
        )
        if total < 8 * 1024**3:
            print("Warning: less than 8 GiB RAM", file=sys.stderr)
        if model and model.stat().st_size > available * 0.6:
            print("Warning: model exceeds 60% of available RAM", file=sys.stderr)
    except (ValueError, OSError, AttributeError, subprocess.SubprocessError):
        print("RAM availability could not be determined")


def read_state() -> dict:
    path = state_file()
    if not path.exists():
        raise ValueError("No managed llama-server found")
    return json.loads(path.read_text())


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def process_identity(pid: int) -> tuple[str, str] | None:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "comm=", "-o", "lstart="],
        capture_output=True,
        text=True,
        check=False,
    )
    parts = result.stdout.strip().rsplit(None, 5)
    if result.returncode or len(parts) != 6:
        return None
    return Path(parts[0]).name, " ".join(parts[1:])


def matches_process(state: dict) -> bool:
    pid = int(state["pid"])
    if not alive(pid):
        return False
    identity = process_identity(pid)
    return bool(
        identity
        and identity[0] == "llama-server"
        and identity[1] == state.get("started")
    )


def serve(args) -> None:
    model = args.model.expanduser().resolve(strict=True)
    if not model.is_file() or model.suffix.lower() != ".gguf":
        raise ValueError("Model must be a GGUF file")
    verify_gguf(model)
    alias = args.alias or model.stem
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", alias):
        raise ValueError(
            "Alias must contain only letters, numbers, dot, underscore or hyphen"
        )
    if (
        not 1 <= args.port <= 65535
        or not 128 <= args.ctx <= 1048576
        or not 1 <= args.threads <= 1024
    ):
        raise ValueError("Invalid port, context size or thread count")
    try:
        socket.inet_pton(socket.AF_INET, args.host)
    except OSError as exc:
        raise ValueError("Host must be an IPv4 address") from exc
    if args.port == 8080 or not port_free(args.host, args.port):
        raise ValueError("Port 8080 is reserved for Pesto or the selected port is busy")
    path = state_file()
    if path.exists():
        previous = read_state()
        if matches_process(previous):
            raise ValueError("A managed llama-server is already running")
        path.unlink()
    hardware(model)
    command = [
        find_server(args.prefix),
        "--model",
        str(model),
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--ctx-size",
        str(args.ctx),
        "--threads",
        str(args.threads),
        "--alias",
        alias,
    ]
    log_path = path.parent / "llama-server.log"
    log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            start_new_session=True,
        )
    finally:
        os.close(log_fd)
    try:
        probe_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
        url = f"http://{probe_host}:{args.port}/health"
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"llama-server exited with status {process.returncode}"
                )
            try:
                with urllib.request.urlopen(url, timeout=2) as response:
                    if 200 <= response.status < 300:
                        break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            raise RuntimeError("llama-server did not become healthy within 120 seconds")
        identity = process_identity(process.pid)
        if not identity or identity[0] != "llama-server":
            raise RuntimeError("Could not verify llama-server process identity")
        record = {
            "pid": process.pid,
            "started": identity[1],
            "port": args.port,
            "host": args.host,
            "alias": alias,
            "executable": command[0],
        }
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(record, output)
        print(f"llama-server running (PID {process.pid})")
    except BaseException:
        process.terminate()
        process.wait(timeout=10)
        raise


def stop() -> None:
    state = read_state()
    pid = int(state["pid"])
    # Do not signal a reused PID, even if it belongs to another llama-server.
    if alive(pid):
        if not matches_process(state):
            raise ValueError("PID no longer identifies the managed llama-server")
        os.kill(pid, signal.SIGTERM)
    state_file().unlink(missing_ok=True)
    print("llama-server stopped")


def environment(docker: bool) -> str:
    state = read_state()
    native = state.get("host", "127.0.0.1")
    if native == "0.0.0.0":
        native = "127.0.0.1"
    host = "host.docker.internal" if docker else native
    return "\n".join(
        [
            "PESTO_LLM_PROVIDER=local",
            f"PESTO_LLM_BASE_URL=http://{host}:{int(state['port'])}/v1",
            f"PESTO_LLM_MODEL={shlex.quote(state['alias'])}",
            "PESTO_LLM_TIMEOUT=600",
        ]
    )


def check() -> None:
    state = read_state()

    async def probe():
        from unittest.mock import patch

        import httpx

        from pesto_core.llm.local_client import LocalLLMClient

        timing = {}
        original_client = httpx.AsyncClient

        class CapturingClient(original_client):
            async def post(self, *args, **kwargs):
                response = await super().post(*args, **kwargs)
                try:
                    reported = response.json().get("timings")
                    if isinstance(reported, dict):
                        timing.update(reported)
                except ValueError:
                    pass
                return response

        host = state.get("host")
        if host in (None, "0.0.0.0"):
            host = "127.0.0.1"
        client = LocalLLMClient(
            base_url=f"http://{host}:{int(state['port'])}/v1",
            model=state["alias"],
        )
        with patch("pesto_core.llm.local_client.httpx.AsyncClient", CapturingClient):
            response = await client.generate(
                'Return a JSON object with message "ok".',
                response_schema={
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                },
            )
        if not isinstance(json.loads(response).get("message"), str):
            raise ValueError("Invalid structured response")
        print("PASS: structured output returned")
        rate = timing.get("predicted_per_second")
        if isinstance(rate, (int, float)) and 0 < rate < 1_000_000:
            print(f"Generation speed: {rate:.1f} tokens/second")

    asyncio.run(probe())
