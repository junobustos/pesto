"""Always-on stderr trace emission (LIT-039) — unit tests.

Every tool impl writes one ``pesto.<tool>`` JSON line to stderr,
unconditionally, without altering the tool response. Emitted from
``tool_impls.py`` so both transports (HTTP and stdio) inherit it.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

from pesto_server.tool_impls import (
    add_documents_impl,
    add_memories_batch_impl,
    add_memory_impl,
    search_memory_impl,
)


def _impl_deps(*, retrieve=None):
    base = AsyncMock()
    base.add = AsyncMock()
    base.add_document = AsyncMock()

    def _count(
        contents,
        namespace_id=None,
        session_id=None,
        source=None,
        provenance=None,
        api_key_id=None,
    ):
        return len(contents)

    base.add_many = AsyncMock(side_effect=_count)
    base.retrieve_with_ids = AsyncMock(
        return_value=(
            [
                {"id": i, "text": t, "source_agent_id": f"agent-{i}"}
                for i, t in enumerate(retrieve, start=1)
            ]
            if retrieve is not None
            else []
        )
    )
    pool = AsyncMock()
    pool.get = lambda tid, aid="default": base
    store = AsyncMock()
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=None)
    return store, pool, base


def _events(capsys) -> list[dict]:
    lines = [
        line
        for line in capsys.readouterr().err.splitlines()
        if line.startswith('{"event": "pesto.')
    ]
    return [json.loads(line) for line in lines]


async def test_add_memory_emits_stderr_event(capsys):
    store, pool, base = _impl_deps()
    result = await add_memory_impl(store, pool, "t", 1, "hello", session_id="sess-1")

    [event] = _events(capsys)
    assert event["event"] == "pesto.add_memory"
    assert event["tenant_id"] == "t"
    assert event["agent_id"] == "default"
    assert event["session_id"] == "sess-1"
    assert event["queued"] == 1
    assert isinstance(event["duration_ms"], int)
    assert "queued" in result  # tool response unchanged by tracing


async def test_search_memory_emits_query_and_result_ids(capsys):
    store, pool, base = _impl_deps(retrieve=["alpha", "beta"])
    results = await search_memory_impl(
        store, pool, "t", 1, "what is alpha?", top_k=2, session_id="sess-2"
    )

    assert results == ["alpha", "beta"]  # response is still plain texts
    [event] = _events(capsys)
    assert event["event"] == "pesto.search_memory"
    assert event["query"] == "what is alpha?"
    assert event["top_k"] == 2
    assert event["result_count"] == 2
    assert event["result_action_ids"] == [1, 2]
    assert event["session_id"] == "sess-2"


async def test_add_documents_emits_queued_count(capsys):
    store, pool, base = _impl_deps()
    await add_documents_impl(store, pool, "t", 1, ["d1", "d2", "d3"])

    [event] = _events(capsys)
    assert event["event"] == "pesto.add_documents"
    assert event["queued"] == 3
    assert event["session_id"] is None


async def test_add_memories_batch_emits_queued_count(capsys):
    store, pool, base = _impl_deps()
    await add_memories_batch_impl(
        store, pool, "t", 1, ["m1", "m2"], session_id="sess-4"
    )

    [event] = _events(capsys)
    assert event["event"] == "pesto.add_memories_batch"
    assert event["queued"] == 2
    assert event["session_id"] == "sess-4"


async def test_error_paths_emit_no_event(capsys):
    store, pool, base = _impl_deps()
    result = await add_documents_impl(store, pool, "t", 1, [])
    assert result.startswith("Error")
    assert _events(capsys) == []


async def test_search_attribution_opt_in(capsys):
    # LIT-040: include_attribution=True prefixes the authoring agent; the
    # default stays plain texts so existing MCP consumers see no change.
    store, pool, base = _impl_deps(retrieve=["alpha"])
    plain = await search_memory_impl(store, pool, "t", 1, "q")
    attributed = await search_memory_impl(
        store, pool, "t", 1, "q", include_attribution=True
    )
    assert plain == ["alpha"]
    assert attributed == ["[from agent-1] alpha"]
