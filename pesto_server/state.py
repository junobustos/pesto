"""Application state shared by the HTTP routes, MCP tools, and lifespan."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .config import ServerConfig

if TYPE_CHECKING:
    from pesto_core.long_term.store import MemoryStore

    from .instances import MemoryBasePool


@dataclass
class AppState:
    store: "MemoryStore"
    pool: "MemoryBasePool"
    config: ServerConfig
    dream_tasks: set[asyncio.Task] = field(default_factory=set)


# Module-level holder: FastMCP tools receive no Request object, so they cannot
# reach app.state — they read the active state from here. The lifespan also
# mirrors the same instance onto app.state.pesto for HTTP-side consumers.
_app_state: AppState | None = None


def get_app_state() -> AppState:
    if _app_state is None:
        raise RuntimeError("App not initialized")
    return _app_state


def set_app_state(state: AppState | None) -> None:
    global _app_state
    _app_state = state


async def build_production_state() -> AppState:
    """Wire the real store, embedder, and LLM client from the environment."""
    config = ServerConfig.from_env()

    from pesto_core.embed import LocalEmbedder
    from pesto_core.llm import create_llm_client
    from pesto_core.long_term.factory import open_memory_store

    from .instances import MemoryBasePool

    llm_client = create_llm_client(gemini_api_key=config.gemini_api_key)
    store = open_memory_store(
        connection_string=config.database_url or None,
        sqlite_path=config.sqlite_path or None,
    )
    try:
        await store.setup()
        embedder = LocalEmbedder()
        await embedder.warm_up()
    except BaseException:
        await store.close()
        raise

    pool = MemoryBasePool(
        store,
        embedder,
        llm_client=llm_client,
        max_size=config.lru_max_size,
    )
    return AppState(store=store, pool=pool, config=config)


def build_test_state(store: "MemoryStore") -> AppState:
    """Wire AppState around an injected (mock or prewired) store for tests."""
    from pesto_core.embed import LocalEmbedder

    from .instances import MemoryBasePool

    embedder = LocalEmbedder()
    pool = MemoryBasePool(store, embedder)
    return AppState(
        store=store,
        pool=pool,
        config=ServerConfig(database_url="test://"),
    )
