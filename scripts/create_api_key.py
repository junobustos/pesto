"""Generate an API key for a tenant. Prints the key once — it is never stored.

Without ``--agent-id`` the key is a tenant-admin key: it may act as any
agent. That is the same behavior as keys created before agent binding, and
what local setup and the first-memory example expect. Pass ``--agent-id``
to bind the key to one agent.
"""

import argparse
import asyncio
import hashlib
import secrets

from pesto_core.long_term.postgres_store import PostgresMemoryStore


async def main(
    tenant_id: str,
    label: str = "",
    agent_id: str | None = None,
    replace_label: bool = False,
) -> str:
    raw_key = "lk_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    bound = agent_id.strip() if agent_id else None
    if bound == "":
        bound = None

    store = PostgresMemoryStore()
    try:
        await store.setup()
        stored_label = label or "local"
        if replace_label:
            await store.create_api_key_replacing_label(
                tenant_id, key_hash, stored_label, agent_id=bound
            )
        else:
            await store.create_api_key(
                tenant_id, key_hash, stored_label, agent_id=bound
            )
    finally:
        await store.close()
    print(f"Tenant:  {tenant_id}")
    if bound:
        print(f"Agent:   {bound}")
    else:
        print("Agent:   (tenant admin — may act as any agent)")
    print(f"API Key: {raw_key}")
    print("(save this — it cannot be recovered)")
    return raw_key


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create a Pesto API key.")
    parser.add_argument("tenant_id")
    parser.add_argument("label", nargs="?", default="")
    parser.add_argument(
        "--agent-id",
        default=None,
        help="Bind the key to this agent. Omit for a tenant-admin key.",
    )
    parser.add_argument(
        "--replace-label",
        action="store_true",
        help="Revoke active keys with this label in the tenant, then create one.",
    )
    args = parser.parse_args()
    asyncio.run(main(args.tenant_id, args.label, args.agent_id, args.replace_label))
