"""Local dream sweep entry point.

Runs the janitor, then one consolidation pass per idle tenant scope. This is
an administrative operation across the configured database, not one user's
MCP request. It is not scheduled automatically by the default Compose stack.
Run manually or through your own scheduler, after taking a private backup:

    docker compose exec server python scripts/dream_sweep.py

For a source installation with a local OpenAI-compatible model:

    DATABASE_URL=... PESTO_LLM_BASE_URL=... PESTO_LLM_MODEL=... \
        python scripts/dream_sweep.py

Exit code 0 when the sweep completed (individual scope failures are contained
and reported in the summary); non-zero only on startup/config errors.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from pesto_core.config import database_url as resolve_database_url
from pesto_core.embed import LocalEmbedder
from pesto_core.llm import create_llm_client, resolve_llm_provider
from pesto_core.long_term.consolidation.sweep import run_sweep
from pesto_core.long_term.factory import open_memory_store
from pesto_core.memory_base import MemoryBase


async def main() -> int:
    database_url = resolve_database_url()
    gemini_api_key = os.environ.get("GEMINI_API_KEY")
    from pesto_core.config import storage_backend

    if storage_backend() == "postgres" and not database_url:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2
    if resolve_llm_provider() == "gemini" and not gemini_api_key:
        # Dreaming synthesizes gists and judges links — no LLM, no sweep.
        print("GEMINI_API_KEY is required", file=sys.stderr)
        return 2

    lease_hours = float(os.environ.get("DREAM_JANITOR_LEASE_HOURS", "2"))

    store = open_memory_store(connection_string=database_url or None)
    await store.setup()
    try:
        embedder = LocalEmbedder()
        await embedder.warm_up()
        llm_client = create_llm_client(gemini_api_key=gemini_api_key)

        async def dream_scope(
            tenant_id: str, agent_id: str | None, namespace_id: str | None
        ) -> dict:
            base = MemoryBase(
                embedder,
                store=store,
                tenant_id=tenant_id,
                agent_id=agent_id or "default",
                llm_client=llm_client,
            )
            return await base.dream(namespace_id=namespace_id)

        report = await run_sweep(store, dream_scope, janitor_lease_hours=lease_hours)
        print(json.dumps(report.as_dict()))
        return 0
    finally:
        await store.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
