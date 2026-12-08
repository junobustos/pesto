"""MemoryBase orchestration of the add pipeline.

These exercise no-store (synchronous, in-memory graph) mode — the place
MemoryBase's own wiring (Memory normalization, add_many, flush/aclose
delegation, LLM bypass) is observable without a DB. The durable fast-ack
queue, FIFO ordering, and crash recovery are covered at the store/STM level
(tests/unit/short_term/test_pipeline.py) and against real Postgres
(test_pipeline_integration.py).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from pesto_core.memory_base import MemoryBase
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame


class FakeEmbedder:
    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]


def _rf() -> ReferenceFrame:
    return ReferenceFrame(goals=["g"], temporal_scope=["past"], field="work")


async def test_no_store_add_persists_to_graph_synchronously():
    base = MemoryBase(FakeEmbedder())
    await base.add("in memory", _rf())
    # No store → encoded inline; present before any flush.
    assert "in memory" in base.long_term_memory.graph
    await base.flush()  # no-op in no-store mode


async def test_add_many_returns_count_and_persists_all():
    base = MemoryBase(FakeEmbedder())
    contents = [f"memory {i}" for i in range(5)]
    queued = await base.add_many(contents)
    await base.flush()
    assert queued == 5
    for c in contents:
        assert c in base.long_term_memory.graph


async def test_memory_instance_normalization_and_value_error():
    base = MemoryBase(FakeEmbedder())
    rf = _rf()
    await base.add(Memory(action="prebuilt", reference_frame=rf))
    assert "prebuilt" in base.long_term_memory.graph

    # Memory + reference_frame is rejected synchronously, at add() not flush().
    with pytest.raises(ValueError, match="do not pass reference_frame"):
        await base.add(Memory(action="x", reference_frame=rf), rf)


async def test_explicit_rf_skips_llm_entirely():
    client = AsyncMock()
    base = MemoryBase(FakeEmbedder(), llm_client=client)
    await base.add("no llm needed", reference_frame=_rf())
    client.generate.assert_not_awaited()
    assert "no llm needed" in base.long_term_memory.graph


async def test_missing_rf_calls_llm():
    import json

    client = AsyncMock()
    client.generate = AsyncMock(
        return_value=json.dumps(
            {
                "goals": ["g"],
                "entities": [],
                "emotional_valence": [],
                "temporal_scope": ["past"],
                "field": "work",
            }
        )
    )
    base = MemoryBase(FakeEmbedder(), llm_client=client)
    await base.add("needs decomposition")
    client.generate.assert_awaited_once()


async def test_aclose_rejects_further_adds():
    base = MemoryBase(FakeEmbedder())
    await base.add("final", reference_frame=_rf())
    await base.aclose()
    assert "final" in base.long_term_memory.graph
    with pytest.raises(RuntimeError):
        await base.add("rejected", reference_frame=_rf())


async def test_dream_requires_store():
    """dream() is a store-backed operation; no-store mode must refuse it."""
    base = MemoryBase(FakeEmbedder())  # no store
    with pytest.raises(RuntimeError, match="requires a persistent store"):
        await base.dream()
