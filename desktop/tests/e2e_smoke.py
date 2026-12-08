"""Exercise desktop IPC against a disposable pgvector database and HTTP server."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    name = "pesto-desktop-e2e-" + uuid.uuid4().hex[:12]
    server = None
    container_started = False
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--detach",
                "--rm",
                "--name",
                name,
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                "POSTGRES_DB=pesto_test",
                "-p",
                "127.0.0.1::5432",
                "pgvector/pgvector:pg17",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        container_started = True
        port_info = subprocess.check_output(
            ["docker", "port", name, "5432/tcp"], text=True
        )
        port = int(port_info.strip().rsplit(":", 1)[1])
        env = os.environ.copy()
        env["DATABASE_URL"] = f"postgresql://postgres@127.0.0.1:{port}/pesto_test"
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT), str(ROOT / "src"), env.get("PYTHONPATH", "")]
        )
        for attempt in range(60):
            ready = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "pg_isready",
                    "-U",
                    "postgres",
                    "-d",
                    "pesto_test",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Disposable database did not start")
        # Capture the synthetic key and pass it only in the test process environment.
        created = subprocess.run(
            [sys.executable, "scripts/create_api_key.py", "desktop_e2e", "fixture"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        match = re.search(r"^API Key:\s+(lk_\S+)$", created.stdout, re.MULTILINE)
        if not match:
            raise RuntimeError("Could not create the synthetic test key")
        env["PESTO_E2E_KEY"] = match.group(1)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            web_port = sock.getsockname()[1]
        env["PESTO_E2E_URL"] = f"http://127.0.0.1:{web_port}"
        env["PESTO_E2E_WIKI"] = str(ROOT / "tests/fixtures/okf/finance")
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "desktop.tests.e2e_server:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(web_port),
                "--log-level",
                "warning",
                "--no-access-log",
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for attempt in range(60):
            if server.poll() is not None:
                raise RuntimeError("Disposable HTTP server failed to start")
            try:
                with urllib.request.urlopen(
                    env["PESTO_E2E_URL"] + "/health", timeout=1
                ) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("Disposable HTTP server did not become healthy")
        subprocess.run(
            [
                "cargo",
                "test",
                "--locked",
                "--manifest-path",
                "desktop/src-tauri/Cargo.toml",
                "e2e_native_command_layer",
                "--",
                "--ignored",
                "--exact",
                "ipc_tests::e2e_native_command_layer",
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )
        return 0
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        if container_started:
            subprocess.run(
                ["docker", "stop", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


if __name__ == "__main__":
    raise SystemExit(main())
