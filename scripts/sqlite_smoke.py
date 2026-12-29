"""Start Pesto on SQLite and check health, add, and search.

Used by CI on Linux, macOS, and Windows. The job sets PESTO_EMBED_STUB=1
and points PESTO_LLM_BASE_URL at a local stub so the run does not download
MiniLM or a chat model. That stub is for CI speed only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = int(os.environ.get("PESTO_SMOKE_PORT", "18081"))
LLM_PORT = int(os.environ.get("PESTO_SMOKE_LLM_PORT", "18082"))


class _StubLLM(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A003
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        frame = {
            "goals": ["find the spare goggles"],
            "entities": ["workshop", "goggles", "shelf"],
            "emotional_valence": [],
            "temporal_scope": ["present"],
            "constraints": [],
            "field": "work",
        }
        body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(frame),
                        }
                    }
                ]
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        body = b'{"data":[]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _request(
    method: str, url: str, payload: dict | None = None, key: str | None = None
):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-API-Key"] = key
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, json.loads(resp.read().decode())


def _wait(url: str, timeout: float = 60) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            status, body = _request("GET", url)
            if status == 200:
                return
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
        time.sleep(0.4)
    raise SystemExit(f"server did not become healthy: {last}")


def main() -> int:
    data_dir = Path(tempfile.mkdtemp(prefix="pesto-sqlite-smoke-"))
    env = os.environ.copy()
    env["PESTO_STORAGE_BACKEND"] = "sqlite"
    env["PESTO_DATA_DIR"] = str(data_dir)
    env["PESTO_SQLITE_PATH"] = str(data_dir / "pesto.db")
    env["PESTO_EMBED_STUB"] = "1"
    env["PESTO_LLM_PROVIDER"] = "local"
    env["PESTO_LLM_BASE_URL"] = f"http://{HOST}:{LLM_PORT}/v1"
    env["PESTO_LLM_MODEL"] = "stub"
    env["PESTO_LLM_API_KEY"] = "stub"
    env["HOST"] = HOST
    env["PORT"] = str(PORT)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT), env.get("PYTHONPATH", "")]
    )

    llm = ThreadingHTTPServer((HOST, LLM_PORT), _StubLLM)
    thread = Thread(target=llm.serve_forever, daemon=True)
    thread.start()

    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "pesto_server.app:app",
            "--host",
            HOST,
            "--port",
            str(PORT),
        ],
        cwd=ROOT,
        env=env,
    )
    try:
        _wait(f"http://{HOST}:{PORT}/health")
        status, health = _request("GET", f"http://{HOST}:{PORT}/health")
        if status != 200 or health.get("status") != "ok":
            raise SystemExit(f"health check failed: {health}")

        key_proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "create_api_key.py"),
                "smoke",
                "ci",
            ],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        api_key = ""
        for line in key_proc.stdout.splitlines():
            if line.startswith("API Key:"):
                api_key = line.split(":", 1)[1].strip()
        if not api_key:
            raise SystemExit("API key was not created")

        note = "The workshop keeps spare goggles on the blue shelf."
        status, added = _request(
            "POST",
            f"http://{HOST}:{PORT}/memories",
            {"content": note},
            key=api_key,
        )
        if status not in {200, 202}:
            raise SystemExit(f"add failed: {status} {added}")

        found = None
        deadline = time.time() + 30
        while time.time() < deadline:
            query = urllib.request.quote("Where are the spare goggles?")
            status, found = _request(
                "GET",
                f"http://{HOST}:{PORT}/memories/search?query={query}",
                key=api_key,
            )
            rows = (
                found
                if isinstance(found, list)
                else found.get("results") or found.get("memories") or []
            )
            texts = []
            for row in rows:
                if isinstance(row, str):
                    texts.append(row)
                elif isinstance(row, dict):
                    texts.append(row.get("text") or row.get("action_text") or "")
            if any("goggles" in text.lower() for text in texts):
                print("PASS sqlite smoke: health, add, and search")
                return 0
            time.sleep(0.5)
        raise SystemExit(f"search did not return the stored memory: {found}")
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        llm.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
