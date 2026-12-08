"""Revoke an API key. Sets revoked_at = now(); the key immediately stops working."""

import argparse
import asyncio
import hashlib
import sys

from sqlalchemy import select

from pesto_core.long_term.postgres_store import PostgresMemoryStore
from pesto_core.long_term.schema import api_keys


async def main(key_id: int | None, plaintext_key: str | None) -> None:
    store = PostgresMemoryStore()
    await store.setup()

    if key_id is None:
        # Resolve plaintext key → id
        key_hash = hashlib.sha256(plaintext_key.encode()).hexdigest()
        async with store._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(api_keys.c.id, api_keys.c.label, api_keys.c.tenant_id).where(
                        api_keys.c.key_hash == key_hash
                    )
                )
            ).first()
        if row is None:
            print("Error: key not found.")
            await store.close()
            sys.exit(1)
        key_id, label, tenant_id = row[0], row[1], row[2]
    else:
        async with store._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(api_keys.c.label, api_keys.c.tenant_id).where(
                        api_keys.c.id == key_id
                    )
                )
            ).first()
        if row is None:
            print(f"Error: no key with id={key_id}.")
            await store.close()
            sys.exit(1)
        label, tenant_id = row[0], row[1]

    revoked = await store.revoke_api_key(key_id)
    await store.close()

    if revoked:
        print(f"Revoked key id={key_id} label={label!r} tenant={tenant_id}")
    else:
        print(f"Key id={key_id} was already revoked.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Revoke a Pesto API key.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--id", type=int, dest="key_id", help="Integer key ID from api_keys table"
    )
    group.add_argument(
        "--key", dest="plaintext_key", help="Plaintext lk_... key to revoke"
    )
    args = parser.parse_args()
    asyncio.run(main(args.key_id, args.plaintext_key))
