"""Startup factory — connects to Postgres and builds MemoryBase."""

from __future__ import annotations

import os

from dotenv import load_dotenv

from ..embed import LocalEmbedder
from ..llm import create_llm_client
from ..long_term.postgres_store import PostgresMemoryStore
from ..memory_base import MemoryBase


async def build_memory_base() -> tuple[MemoryBase, PostgresMemoryStore, str, str]:
    """Create a MemoryBase backed by Postgres.

    Returns (base, store, tenant_id, agent_id).
    Raises ``ValueError`` if DATABASE_URL is unset.
    """
    # Priority: process env > credentials file > .env
    # (load_credentials uses setdefault; load_dotenv does not override either)
    load_dotenv()
    tenant_id = os.environ.get("PESTO_TENANT_ID", "default")
    agent_id = os.environ.get("PESTO_AGENT_ID", "default")
    llm_client = create_llm_client()
    store = PostgresMemoryStore()
    await store.setup()
    base = MemoryBase(
        embedder=LocalEmbedder(),
        store=store,
        tenant_id=tenant_id,
        agent_id=agent_id,
        llm_client=llm_client,
        stm_rf_concurrency=max(1, int(os.environ.get("PESTO_RF_CONCURRENCY", "1"))),
    )
    return base, store, tenant_id, agent_id
