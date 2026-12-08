"""Verify llm_client threads through MemoryBase and LongTermMemory."""

import json
from unittest.mock import AsyncMock

from pesto_core.memory_base import MemoryBase


class _FakeEmbedder:
    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]


async def test_llm_client_forwarded_to_long_term_memory():
    mock_client = object()
    base = MemoryBase(llm_client=mock_client)
    assert base._llm_client is mock_client
    assert base.long_term_memory._llm_client is mock_client


def _make_mock_llm_client():
    """Create a mock LLM client that returns a valid RF JSON response."""
    rf_json = json.dumps(
        {
            "goals": ["test"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "work",
        }
    )
    client = AsyncMock()
    client.generate = AsyncMock(return_value=rf_json)
    return client


async def test_add_passes_llm_client_to_generate_reference_frame():
    mock_client = _make_mock_llm_client()
    base = MemoryBase(_FakeEmbedder(), llm_client=mock_client)

    # Fast-ack: the LLM call happens in the background pipeline, so the
    # assertion holds only after the queue drains.
    await base.add("test action")
    await base.flush()

    mock_client.generate.assert_awaited_once()


async def test_retrieve_passes_llm_client_to_generate_reference_frame():
    mock_client = _make_mock_llm_client()
    base = MemoryBase(llm_client=mock_client)

    result = await base.retrieve("test query")

    mock_client.generate.assert_awaited_once()
    assert result == []


async def test_default_llm_client_is_none():
    base = MemoryBase()
    assert base._llm_client is None
    assert base.long_term_memory._llm_client is None
