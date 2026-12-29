"""Live local release checks using synthetic data in unique test tenants.

Run inside the server container of a disposable stack. No real keys or memory
text are printed. Test tenants and audit metadata remain for inspection; their
keys are revoked on exit. This is not a restart/restore or performance benchmark.
"""

import asyncio
import hashlib
import os
import secrets
import time
import uuid

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from pesto_core.llm import resolve_llm_provider
from pesto_core.long_term.factory import open_memory_store

EXPECTED_TOOLS = {
    "add_memory",
    "search_memory",
    "add_memories_batch",
    "add_documents",
    "dream",
    "create_namespace",
    "list_namespaces",
}


def check(condition: bool, description: str) -> None:
    if not condition:
        raise AssertionError(description)
    print(f"PASS {description}")


async def wait_for_count(client: httpx.AsyncClient, count: int, timeout: float) -> list:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = await client.get("/memories", params={"agent_id": "smoke"})
        response.raise_for_status()
        rows = response.json()
        if len(rows) >= count:
            return rows
        await asyncio.sleep(2)
    raise AssertionError("memory processing did not finish within the smoke timeout")


async def main() -> None:
    if resolve_llm_provider() != "local":
        raise SystemExit(
            "Smoke checks require a local model; hosted calls are disabled."
        )
    timeout = float(os.environ.get("PESTO_SMOKE_TIMEOUT", "600"))
    store = open_memory_store()
    await store.setup()
    tenants = [f"pesto-smoke-{uuid.uuid4().hex}" for _ in range(2)]
    keys = ["lk_" + secrets.token_urlsafe(32) for _ in tenants]
    base_url = "http://127.0.0.1:8080"
    try:
        for tenant, key in zip(tenants, keys):
            await store.create_api_key(
                tenant, hashlib.sha256(key.encode()).hexdigest(), "smoke"
            )
        async with (
            httpx.AsyncClient(
                base_url=base_url, headers={"X-API-Key": keys[0]}, timeout=timeout
            ) as client,
            httpx.AsyncClient(
                base_url=base_url, headers={"X-API-Key": keys[1]}, timeout=timeout
            ) as other,
        ):
            response = await client.get("/tenant")
            check(
                response.status_code == 200
                and response.json()["tenant_id"] == tenants[0],
                "key resolves to its tenant",
            )
            response = await client.post(
                "/memories",
                json={
                    "content": "The smoke tester's favorite fruit is a pear.",
                    "agent_id": "smoke",
                },
            )
            check(response.status_code in (200, 201, 202), "HTTP memory write accepted")
            rows = await wait_for_count(client, 1, timeout)
            check(bool(rows), "memory persisted through the real local model")
            response = await client.get(
                "/memories/search",
                params={
                    "query": "What fruit does the smoke tester prefer?",
                    "agent_id": "smoke",
                },
            )
            check(
                response.status_code == 200
                and any("pear" in row["text"].lower() for row in response.json()),
                "HTTP search retrieves the planted fact",
            )
            response = await other.get("/memories", params={"agent_id": "smoke"})
            check(
                response.status_code == 200 and response.json() == [],
                "second tenant cannot list the first tenant's memory",
            )
            response = await other.get(f"/memories/{rows[0]['id']}/trace")
            check(
                response.status_code == 404,
                "second tenant cannot inspect the first tenant's memory",
            )

            transport = StreamableHttpTransport(
                base_url + "/mcp/", headers={"X-API-Key": keys[0]}
            )
            async with Client(transport, timeout=timeout) as mcp:
                check(
                    EXPECTED_TOOLS <= {tool.name for tool in await mcp.list_tools()},
                    "MCP search and namespace tools discovered",
                )
                result = await mcp.call_tool(
                    "search_memory",
                    {"query": "favorite fruit pear", "agent_id": "smoke"},
                )
                check(
                    not result.is_error and "pear" in str(result.data).lower(),
                    "MCP search retrieves the planted fact",
                )
                result = await mcp.call_tool(
                    "add_memory",
                    {
                        "content": "The smoke tester writes in a green notebook.",
                        "agent_id": "smoke",
                    },
                )
                check(not result.is_error, "MCP memory write accepted")
                await wait_for_count(client, 2, timeout)
                result = await mcp.call_tool("dream", {"agent_id": "smoke"})
                check(
                    not result.is_error and "error" not in (result.data or {}),
                    "MCP consolidation completes on a new scope",
                )

            response = await client.post(
                "/documents",
                data={"agent_id": "smoke"},
                files={
                    "file": (
                        "synthetic.txt",
                        b"The smoke tester keeps a blue umbrella by the door.",
                        "text/plain",
                    )
                },
            )
            check(response.status_code == 202, "document upload accepted")
            rows = await wait_for_count(client, 3, timeout)
            check(
                any("umbrella" in row["text"].lower() for row in rows),
                "document processed into memory",
            )
            for row in rows:
                response = await client.delete(
                    f"/memories/{row['id']}", params={"agent_id": "smoke"}
                )
                check(response.status_code == 200, "synthetic memory deleted")
            response = await client.get("/memories", params={"agent_id": "smoke"})
            check(
                response.status_code == 200 and response.json() == [],
                "deleted memories no longer listed",
            )
    finally:
        try:
            for tenant in tenants:
                for key in await store.list_api_keys(tenant):
                    await store.revoke_tenant_api_key(tenant, key["id"])
        finally:
            await store.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as error:
        # HTTP exceptions may include sensitive URLs/headers in other runtimes.
        raise SystemExit(
            f"FAIL live smoke check ({type(error).__name__}); "
            "inspect private server logs"
        ) from None
