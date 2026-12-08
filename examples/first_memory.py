"""Try one memory through local HTTP, then delete only this example's memory."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
import time
import uuid
from urllib.parse import urlsplit

import httpx

MEMORY = "The example gardener keeps a green notebook in the tool shed."
QUERY = "Where does the example gardener keep the notebook?"


def local_url(value: str) -> str:
    """Do not send the entered key to a remote host or follow redirects."""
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
            "Use a local HTTP URL, e.g. http://localhost:8080"
        )
    return value.rstrip("/")


async def try_memory(client: httpx.AsyncClient, *, timeout: float = 300) -> None:
    # Never reuse a user's agent or operate on a whole tenant/database.
    # This fresh id requires a tenant-admin key. A bound key is rejected.
    agent = f"pesto-example-{uuid.uuid4().hex}"
    print(f"Example scope: {agent}")
    memory_ids: list[int] = []
    try:
        response = await client.post(
            "/memories", json={"content": MEMORY, "agent_id": agent}
        )
        response.raise_for_status()
        print("Memory accepted. Waiting for local processing...")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = await client.get("/memories", params={"agent_id": agent})
            response.raise_for_status()
            rows = response.json()
            memory_ids = [
                row["id"] for row in rows if row.get("agent_id", agent) == agent
            ]
            if memory_ids:
                break
            await asyncio.sleep(2)
        else:
            raise TimeoutError("The example memory is still processing")

        response = await client.get(
            "/memories/search", params={"query": QUERY, "agent_id": agent, "top_k": 5}
        )
        response.raise_for_status()
        if not any("tool shed" in row["text"].lower() for row in response.json()):
            raise ValueError("Search did not retrieve the example fact")
        print("Success: search retrieved the notebook's location in the tool shed.")
    finally:
        for memory_id in memory_ids:
            response = await client.delete(
                f"/memories/{memory_id}", params={"agent_id": agent}
            )
            response.raise_for_status()
        if memory_ids:
            print("Deleted this example's memory. Audit records may remain.")
        else:
            print("If the write finishes later, remove it in the example scope above.")


async def run(base_url: str, key: str, timeout: float) -> None:
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"X-API-Key": key},
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        await try_memory(client, timeout=timeout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", type=local_url, default="http://localhost:8080")
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    key = getpass.getpass("Pesto API key (hidden): ").strip()
    if not key:
        parser.error("An API key is required")
    try:
        asyncio.run(run(args.url, key, args.timeout))
    except Exception as error:
        # Never print exception bodies, headers, URLs, or a user's credentials.
        print(f"Example failed ({type(error).__name__}). Check Pesto's local logs.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
