"""Read-only local readiness checks. Never prints keys, URLs, or memory text."""

import asyncio
import sys

from sqlalchemy import text

from pesto_core.llm import create_llm_client, resolve_llm_provider
from pesto_core.long_term.postgres_store import PostgresMemoryStore


async def main() -> int:
    failures = 0
    try:
        store = PostgresMemoryStore()
        try:
            async with store._engine.connect() as conn:
                await conn.execute(text("SELECT 1 FROM alembic_version LIMIT 1"))
            print("PASS database and migration metadata are reachable")
        finally:
            await store.close()
    except Exception:
        print("FAIL database: check docker compose ps and server startup logs")
        failures += 1
    try:
        if resolve_llm_provider() != "local":
            print("SKIP model probe: hosted provider selected; no paid request sent")
        else:
            client = create_llm_client()
            response = await client.generate(
                'Return a JSON object with status set to "ok".',
                temperature=0,
                response_schema={
                    "type": "object",
                    "properties": {"status": {"type": "string", "enum": ["ok"]}},
                    "required": ["status"],
                    "additionalProperties": False,
                },
            )
            import json

            if json.loads(response).get("status") != "ok":
                raise ValueError("Invalid structured response")
            print("PASS local model produces structured responses")
    except Exception:
        print("FAIL local model: pull PESTO_LLM_MODEL and check its endpoint")
        failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
