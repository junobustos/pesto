"""The quickstart demo stays local, sample-only, and free of real keys."""

import argparse
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "examples" / "quickstart-demo"
FORBIDDEN = ("Houston", "meetup", "presenter", "fictional", "meetup-demo")


def _seed_module():
    path = DEMO / "seed_demo.py"
    spec = importlib.util.spec_from_file_location("quickstart_seed_demo", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_demo_rejects_nonlocal_urls():
    seed = _seed_module()
    with pytest.raises(argparse.ArgumentTypeError):
        seed.local_url("https://example.com")
    assert seed.local_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"


def test_quickstart_demo_files_use_sample_notes_and_document_mcp():
    seed = (DEMO / "seed_demo.py").read_text()
    walk = (DEMO / "demo_walkthrough.sh").read_text()
    readme = (DEMO / "README.md").read_text()
    module = _seed_module()
    blob = "\n".join((seed, walk, readme)).lower()
    for term in FORBIDDEN:
        assert term.lower() not in blob
    assert "Harbor workshop" in seed
    assert "Garden plot" in seed
    assert "Only you" in seed
    assert module.GOGGLES in seed
    assert module.ONLY_YOU_NOTE in seed
    assert "hide_replaced_note" in seed
    assert 'relation_type": "supersedes"' in seed
    assert "/undelete" in walk
    assert "Before undo:" in walk
    assert "After undo:" in walk
    assert "supersede/undo" not in walk
    assert "YOUR_PESTO_API_KEY" in walk
    assert "mcpServers" in walk
    assert "soft-deleted" in readme
    assert "undelete" in readme
    assert "litica.org" in readme
    assert "discord.gg/JNWecpmZm" in readme
    assert "lk_" not in seed
    assert "lk_" not in walk


class _DemoHost(BaseHTTPRequestHandler):
    memories: dict[int, dict] = {}
    spaces: dict[str, str] = {}
    relations: list[tuple[int, int]] = []
    next_id = 1
    calls: list[tuple[str, str]] = []

    def log_message(self, format, *args):
        return

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _send(self, code: int, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        self.calls.append(("GET", parsed.path))
        if parsed.path == "/health":
            self._send(200, {"status": "ok"})
            return
        if parsed.path == "/namespaces":
            self._send(
                200,
                {
                    "namespaces": [
                        {"name": name, "namespace_id": space_id}
                        for name, space_id in self.spaces.items()
                    ]
                },
            )
            return
        if parsed.path == "/memories":
            query = parse_qs(parsed.query)
            namespace_id = query.get("namespace_id", [None])[0]
            rows = []
            for row in self.memories.values():
                if row["deleted_at"]:
                    continue
                if namespace_id is None and row["namespace_id"] is not None:
                    continue
                if namespace_id is not None and row["namespace_id"] != namespace_id:
                    continue
                rows.append({"id": row["id"], "text": row["text"]})
            self._send(200, rows)
            return
        if parsed.path.startswith("/memories/") and parsed.path.endswith("/receipt"):
            memory_id = int(parsed.path.split("/")[2])
            row = self.memories.get(memory_id)
            if row is None:
                self._send(404, {"detail": "missing"})
                return
            replaced_by = [
                {"id": newer, "text": self.memories[newer]["text"]}
                for newer, older in self.relations
                if older == memory_id
            ]
            self._send(
                200,
                {
                    "id": memory_id,
                    "text": row["text"],
                    "deleted_at": row["deleted_at"],
                    "replaced_by": replaced_by,
                },
            )
            return
        self._send(404, {"detail": "missing"})

    def do_POST(self):
        parsed = urlparse(self.path)
        self.calls.append(("POST", parsed.path))
        body = self._read_json()
        if parsed.path == "/namespaces":
            space_id = f"space-{len(self.spaces) + 1}"
            self.spaces[body["name"]] = space_id
            self._send(201, {"namespace_id": space_id, "name": body["name"]})
            return
        if parsed.path == "/memories":
            memory_id = self.next_id
            type(self).next_id += 1
            self.memories[memory_id] = {
                "id": memory_id,
                "text": body["content"],
                "namespace_id": body.get("namespace_id"),
                "deleted_at": None,
            }
            self._send(202, {"queued": True})
            return
        if parsed.path == "/relations":
            self.relations.append((body["from_action_id"], body["to_action_id"]))
            self._send(201, {"ok": True})
            return
        self._send(404, {"detail": "missing"})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        self.calls.append(("DELETE", parsed.path))
        memory_id = int(parsed.path.rsplit("/", 1)[-1])
        row = self.memories.get(memory_id)
        if row is None or row["deleted_at"]:
            self._send(404, {"detail": "missing"})
            return
        row["deleted_at"] = "2026-01-15T00:00:00+00:00"
        self._send(200, {"deleted": memory_id})


@pytest.fixture
def demo_host():
    _DemoHost.memories = {}
    _DemoHost.spaces = {}
    _DemoHost.relations = []
    _DemoHost.next_id = 1
    _DemoHost.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _DemoHost)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", _DemoHost
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_seed_records_supersede_then_soft_deletes_the_older_note(demo_host):
    seed = _seed_module()
    url, handler = demo_host
    host = seed.Host(url, "demo-key", timeout=5)
    state = seed.seed(host, timeout=5)
    older_id = state["older_session_id"]
    newer_id = state["newer_session_id"]
    assert (newer_id, older_id) in handler.relations
    assert handler.memories[older_id]["deleted_at"]
    assert handler.memories[newer_id]["deleted_at"] is None
    assert ("DELETE", f"/memories/{older_id}") in handler.calls
    listed = host.request(
        "GET",
        "/memories",
        query={
            "agent_id": seed.AGENT,
            "namespace_id": state["spaces"][seed.HARBOR],
            "top_k": "50",
        },
    )
    texts = [row["text"] for row in listed]
    assert seed.NEWER_TIME in texts
    assert seed.OLDER_TIME not in texts

    again = seed.seed(
        host,
        timeout=5,
        previous={
            "older_session_id": older_id,
            "newer_session_id": newer_id,
        },
    )
    assert again["older_session_id"] == older_id
    assert handler.calls.count(("DELETE", f"/memories/{older_id}")) == 1
