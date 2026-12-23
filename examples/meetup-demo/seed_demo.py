"""Seed a fictional meetup workspace through the Pesto HTTP API.

The script talks only to a local Pesto host. It creates two Spaces, writes
Only you notes, related facts, and one superseded fact. It never prints the
API key.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

AGENT = "meetup-demo"
HARBOR = "Harbor workshop"
GARDEN = "Garden plot"
GOGGLES = "The Harbor workshop stores spare goggles on the blue shelf."
OLDER_TIME = "The January meetup starts at 6:30 in the Harbor workshop."
NEWER_TIME = "The January meetup starts at 7:00 in the Harbor workshop."
ONLY_YOU_NOTE = "The spare demo laptop key is in the blue tin beside the door."
STATE_NAME = ".meetup-demo-state.json"


def local_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise argparse.ArgumentTypeError(
            "Use a local HTTP URL, e.g. http://127.0.0.1:8080"
        )
    return value.rstrip("/")


def load_key(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    env_key = os.environ.get("PESTO_API_KEY", "").strip()
    if env_key:
        return env_key
    key_file = Path.home() / ".config" / "pesto" / "host-api-key"
    if key_file.is_file():
        return key_file.read_text(encoding="utf-8").strip()
    raise SystemExit(
        "Set PESTO_API_KEY, pass --key, or install a host key at "
        "~/.config/pesto/host-api-key."
    )


class Host:
    def __init__(self, base_url: str, key: str, timeout: float) -> None:
        self.base_url = base_url
        self.key = key
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: dict | None = None,
    ) -> object:
        url = self.base_url + path
        if query:
            url += "?" + urlencode(query)
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"X-API-Key": self.key, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except HTTPError as error:
            detail = error.read().decode("utf-8", "replace")
            raise SystemExit(
                f"{method} {path} failed ({error.code}): {detail}"
            ) from error
        except URLError as error:
            raise SystemExit(
                f"Could not reach {self.base_url}: {error.reason}"
            ) from error
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))


def list_spaces(host: Host) -> dict[str, str]:
    payload = host.request("GET", "/namespaces")
    assert isinstance(payload, dict)
    found: dict[str, str] = {}
    for row in payload.get("namespaces", []):
        found[str(row["name"])] = str(row["namespace_id"])
    return found


def ensure_space(host: Host, name: str) -> str:
    existing = list_spaces(host)
    if name in existing:
        return existing[name]
    created = host.request(
        "POST",
        "/namespaces",
        body={"name": name, "read_policy": "open", "write_policy": "open"},
    )
    assert isinstance(created, dict)
    return str(created["namespace_id"])


def list_memories(
    host: Host, *, namespace_id: str | None = None, include_archived: bool = False
) -> list[dict]:
    query = {
        "agent_id": AGENT,
        "top_k": "50",
        "include_archived": "true" if include_archived else "false",
    }
    if namespace_id is not None:
        query["namespace_id"] = namespace_id
    rows = host.request("GET", "/memories", query=query)
    assert isinstance(rows, list)
    return rows


def wait_for_text(
    host: Host,
    text: str,
    *,
    namespace_id: str | None,
    timeout: float,
) -> dict:
    deadline = time.monotonic() + timeout
    needle = text.lower()
    while time.monotonic() < deadline:
        for row in list_memories(
            host, namespace_id=namespace_id, include_archived=True
        ):
            if needle in str(row.get("text", "")).lower():
                return row
        time.sleep(2)
    raise SystemExit(f"Timed out waiting for memory: {text}")


def add_memory(host: Host, text: str, *, namespace_id: str | None) -> None:
    body: dict[str, str] = {"content": text, "agent_id": AGENT}
    if namespace_id is not None:
        body["namespace_id"] = namespace_id
    host.request("POST", "/memories", body=body)


def ensure_memory(
    host: Host, text: str, *, namespace_id: str | None, timeout: float
) -> dict:
    for row in list_memories(host, namespace_id=namespace_id, include_archived=True):
        if text.lower() in str(row.get("text", "")).lower():
            return row
    add_memory(host, text, namespace_id=namespace_id)
    return wait_for_text(host, text, namespace_id=namespace_id, timeout=timeout)


def supersede(host: Host, newer_id: int, older_id: int) -> None:
    host.request(
        "POST",
        "/relations",
        body={
            "from_action_id": newer_id,
            "to_action_id": older_id,
            "relation_type": "supersedes",
            "agent_id": AGENT,
        },
    )


def seed(host: Host, timeout: float) -> dict:
    harbor_id = ensure_space(host, HARBOR)
    garden_id = ensure_space(host, GARDEN)

    only_you = ensure_memory(host, ONLY_YOU_NOTE, namespace_id=None, timeout=timeout)
    goggles = ensure_memory(host, GOGGLES, namespace_id=harbor_id, timeout=timeout)
    kettle = ensure_memory(
        host,
        "Room 4 in the Harbor workshop has a whiteboard and a kettle.",
        namespace_id=harbor_id,
        timeout=timeout,
    )
    garden = ensure_memory(
        host,
        "The Garden plot stores spare gloves in the green crate.",
        namespace_id=garden_id,
        timeout=timeout,
    )
    older = ensure_memory(host, OLDER_TIME, namespace_id=harbor_id, timeout=timeout)
    newer = ensure_memory(host, NEWER_TIME, namespace_id=harbor_id, timeout=timeout)
    supersede(host, int(newer["id"]), int(older["id"]))

    return {
        "agent_id": AGENT,
        "spaces": {HARBOR: harbor_id, GARDEN: garden_id},
        "only_you_id": int(only_you["id"]),
        "goggles_id": int(goggles["id"]),
        "kettle_id": int(kettle["id"]),
        "garden_id": int(garden["id"]),
        "older_meetup_id": int(older["id"]),
        "newer_meetup_id": int(newer["id"]),
        "queries": {
            "only_you": "Where is the spare demo laptop key?",
            "harbor": "Where are the spare goggles?",
            "garden": "Where are the spare gloves?",
            "meetup": "When does the January meetup start?",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", type=local_url, default="http://127.0.0.1:8080")
    parser.add_argument("--key", default=None)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument(
        "--state",
        default=str(Path(__file__).resolve().parent / STATE_NAME),
        help="Where to write Space ids and memory ids for the walkthrough.",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    host = Host(args.url, load_key(args.key), timeout=min(args.timeout, 60))
    health = host.request("GET", "/health")
    if not isinstance(health, dict) or health.get("status") != "ok":
        raise SystemExit("The host did not return a healthy status.")
    state = seed(host, args.timeout)
    state_path = Path(args.state)
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print("Seeded a fictional meetup workspace.")
    print(f"Harbor workshop Space: {state['spaces'][HARBOR]}")
    print(f"Garden plot Space: {state['spaces'][GARDEN]}")
    print(f"Only you note id: {state['only_you_id']}")
    print(f"Superseded meetup note id: {state['older_meetup_id']}")
    print(f"Newer meetup note id: {state['newer_meetup_id']}")
    print(f"Wrote {state_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
