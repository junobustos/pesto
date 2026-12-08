"""LRU-cached MemoryBase pool keyed by (tenant_id, agent_id)."""

from __future__ import annotations

import asyncio
import os
import weakref
from typing import TYPE_CHECKING

from cachetools import LRUCache
from loguru import logger

from pesto_core.memory_base import MemoryBase

if TYPE_CHECKING:
    from pesto_core.embed import Embedder
    from pesto_core.llm.base import LLMClient
    from pesto_core.long_term.store import MemoryStore


class MemoryBasePool:
    """Cache of MemoryBase instances sharing a single store/embedder/llm_client."""

    def __init__(
        self,
        store: "MemoryStore",
        embedder: "Embedder",
        llm_client: "LLMClient | None" = None,
        max_size: int = 1000,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._llm_client = llm_client
        self._cache: LRUCache[tuple[str, str], MemoryBase] = LRUCache(maxsize=max_size)
        # Every instance ever created, weakly. LRU eviction drops the strong
        # reference, but an evicted instance with a draining write queue stays
        # alive (its worker task references it) and stays visible here, so
        # aclose() can flush it on shutdown. Fully drained instances get GC'd
        # and fall out on their own.
        self._all: weakref.WeakSet[MemoryBase] = weakref.WeakSet()

    def get(self, tenant_id: str, agent_id: str = "default") -> MemoryBase:
        key = (tenant_id, agent_id)
        if key not in self._cache:
            base = MemoryBase(
                self._embedder,
                store=self._store,
                tenant_id=tenant_id,
                agent_id=agent_id,
                llm_client=self._llm_client,
                stm_rf_concurrency=max(
                    1, int(os.environ.get("PESTO_RF_CONCURRENCY", "1"))
                ),
            )
            self._cache[key] = base
            self._all.add(base)
        return self._cache[key]

    async def aclose(self, *, timeout: float = 8.0) -> None:
        """Best-effort drain of every live MemoryBase write queue.

        Timeout fits inside Cloud Run's ~10s SIGTERM grace; anything still
        queued after it is lost (the documented fast-ack data-loss window).
        """
        bases = list(self._all)
        if not bases:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*(b.flush() for b in bases), return_exceptions=True),
                timeout,
            )
        except TimeoutError:
            logger.warning(
                "Shutdown drain timed out after {}s; queued memories may be lost",
                timeout,
            )
