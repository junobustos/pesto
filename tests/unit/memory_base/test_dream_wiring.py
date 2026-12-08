"""MemoryBase.dream wiring: the persist_gist closure it hands the Dreamer.

The gist write path must match the ordinary encode path: values converge on
stored spellings (LIT-043 resolution) before anything is embedded or
persisted, so exact-string linking fires for the gist exactly as it does for
encoder adds.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from pesto_core.memory_base import MemoryBase
from pesto_core.reference_frame.schemas import ReferenceFrame


class FakeEmbedder:
    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]


def _store_mock() -> MagicMock:
    store = MagicMock()
    # LIT-043 seam: the stored corpus already spells this value "customers".
    store.get_nearest_domain_value = AsyncMock(return_value=("customers", 0.95))
    store.add_memory = AsyncMock(
        return_value={"action_id": 7, "links_created": 0, "linked_action_ids": []}
    )
    return store


async def _captured_persist_gist(store) -> AsyncMock:
    """Run dream() with Dreamer patched out; return the persist_gist closure."""
    base = MemoryBase(
        FakeEmbedder(),
        store=store,
        tenant_id="t1",
        agent_id="a1",
        llm_client=AsyncMock(),  # dream() refuses to start without one
    )
    with patch("pesto_core.long_term.consolidation.Dreamer") as dreamer_cls:
        dreamer_cls.return_value.dream = AsyncMock(
            return_value=SimpleNamespace(as_dict=lambda: {})
        )
        await base.dream()
    return dreamer_cls.call_args.kwargs["persist_gist"]


async def test_dream_without_llm_client_fails_fast_and_opens_no_run():
    """Library callers can omit llm_client. dream() must refuse with a clear
    error — not crash with AttributeError deep in the pass after opening a
    dream_runs row that then gets marked 'failed' on every invocation."""
    import pytest

    store = _store_mock()
    base = MemoryBase(FakeEmbedder(), store=store, tenant_id="t1", agent_id="a1")
    assert base._llm_client is None

    with pytest.raises(RuntimeError, match="LLM client"):
        await base.dream()

    store.start_dream_run.assert_not_called()


async def test_persist_gist_resolves_values_against_stored_corpus():
    store = _store_mock()
    persist_gist = await _captured_persist_gist(store)

    await persist_gist(
        "quarterly sync with enterprise customers",
        ReferenceFrame(entities=["enterprise customers"]),
        0.7,
        namespace_id=None,
        agent_id="a1",
    )

    store.get_nearest_domain_value.assert_awaited()
    memory = store.add_memory.await_args.args[2]
    rf = memory.reference_frame
    rf_dict = rf.to_dict() if hasattr(rf, "to_dict") else dict(rf)
    assert rf_dict["entities"] == ["customers"]


async def test_persist_gist_passes_text_embedding_through():
    store = _store_mock()
    persist_gist = await _captured_persist_gist(store)

    await persist_gist(
        "quarterly sync with enterprise customers",
        ReferenceFrame(entities=["enterprise customers"]),
        0.7,
        namespace_id=None,
        agent_id="a1",
    )

    assert store.add_memory.await_args.kwargs["text_embedding"] is not None


async def test_dream_gate_serializes_different_scopes_across_bases():
    import asyncio
    from types import SimpleNamespace

    from pesto_core.long_term.consolidation.gate import release, reserve

    store = AsyncMock()
    a = MemoryBase(
        store=store, tenant_id="tenant", agent_id="a", llm_client=AsyncMock()
    )
    b = MemoryBase(
        store=store, tenant_id="tenant", agent_id="b", llm_client=AsyncMock()
    )
    started = asyncio.Event()
    finish = asyncio.Event()

    async def work(**kwargs):
        started.set()
        await finish.wait()
        return SimpleNamespace(as_dict=lambda: {"run_id": kwargs["run_id"]})

    with patch("pesto_core.long_term.consolidation.Dreamer") as dreamer:
        dreamer.return_value.dream = AsyncMock(side_effect=work)
        first = asyncio.create_task(a.dream())
        await started.wait()
        blocked = await b.dream()
        assert "running" in blocked["skipped"]
        assert blocked["running_run_id"]
        finish.set()
        result = await first
        assert result["run_id"] == blocked["running_run_id"]
    reservation, active = reserve("tenant")
    assert reservation is not None and active is None
    release(reservation)
