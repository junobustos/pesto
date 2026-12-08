"""Write-pipeline integration tests: fast-ack queue → real Postgres.

Validates the feature end to end at the MemoryBase level — FIFO persistence,
link-scan correctness through the queue, add_many, and aclose draining —
against a real store. Skipped if DATABASE_URL unset.
"""

import asyncio
import json
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import text

from pesto_core.memory_base import MemoryBase
from pesto_core.reference_frame.schemas import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")

AGENT_ID = "default"


class FakeEmbedder384:
    """Deterministic 384-dim embedder (schema requires vector(384))."""

    def __init__(self) -> None:
        self._count = 0

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        out = []
        for _ in texts:
            vec = [0.0] * 384
            vec[self._count % 384] = 1.0
            self._count += 1
            out.append(vec)
        return out


def _stub_llm_client() -> AsyncMock:
    rf_json = json.dumps(
        {
            "goals": ["batch goal"],
            "entities": ["batch entity"],
            "emotional_valence": [],
            "temporal_scope": ["past"],
            "field": "work",
        }
    )
    client = AsyncMock()
    client.generate = AsyncMock(return_value=rf_json)
    return client


def _rf(goal: str) -> ReferenceFrame:
    return ReferenceFrame(
        goals=[goal], entities=[], temporal_scope=["past"], field="work"
    )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    return f"test_pipeline_{uuid.uuid4().hex[:8]}"


def _make_base(store, tenant, **kwargs) -> MemoryBase:
    return MemoryBase(
        FakeEmbedder384(), store=store, tenant_id=tenant, agent_id=AGENT_ID, **kwargs
    )


async def _texts_in_id_order(store, tenant) -> list[str]:
    action_ids = await store.list_action_ids(tenant, agent_id=AGENT_ID)
    subgraphs = await store.get_action_subgraphs(tenant, sorted(action_ids))
    return [sg["action_text"] for sg in subgraphs]


async def test_fast_ack_then_flush_persists_all_integration(store, tenant):
    base = _make_base(store, tenant)
    for i in range(10):
        await base.add(f"pipeline memory {i}", reference_frame=_rf(f"goal {i}"))
    await base.flush()
    assert len(await store.list_action_ids(tenant, agent_id=AGENT_ID)) == 10


async def test_sequential_adds_persist_in_call_order_integration(store, tenant):
    """Sequential adds persist in exact call order — the determinism the eval
    seeder relies on (it adds in a for-loop, awaiting each)."""
    base = _make_base(store, tenant)
    texts = [f"ordered memory {i}" for i in range(8)]
    for i, t in enumerate(texts):
        await base.add(t, reference_frame=_rf(f"goal {i}"))
    await base.flush()
    assert await _texts_in_id_order(store, tenant) == texts


async def test_concurrent_adds_all_persist_exactly_once_integration(store, tenant):
    """Concurrent adds order by commit, not call (the durable enqueue is an
    async round-trip) — but every memory must land exactly once, and
    persistence stays strictly serial (link-scan safety)."""
    base = _make_base(store, tenant)
    texts = {f"concurrent memory {i}" for i in range(12)}
    await asyncio.gather(
        *(base.add(t, reference_frame=_rf(f"goal {i}")) for i, t in enumerate(texts))
    )
    await base.flush()
    persisted = await _texts_in_id_order(store, tenant)
    assert sorted(persisted) == sorted(texts)  # all land, none duplicated


async def test_two_hop_links_created_across_queued_items_integration(store, tenant):
    """Two queued memories sharing a goal value must end up linked — proves
    serial persistence preserves the link-scan correctness through the queue."""
    base = _make_base(store, tenant)
    await base.add("first about the launch", reference_frame=_rf("shared goal"))
    await base.add("second about the launch", reference_frame=_rf("shared goal"))
    await base.flush()

    ids = await store.list_action_ids(tenant, agent_id=AGENT_ID)
    assert len(ids) == 2
    linked = await store.get_linked_action_ids(tenant, ids, agent_id=AGENT_ID)
    assert linked[ids[0]] == [ids[1]]
    assert linked[ids[1]] == [ids[0]]


async def test_add_many_persists_in_order_integration(store, tenant):
    base = _make_base(store, tenant, llm_client=_stub_llm_client())
    contents = [f"batched memory {i}" for i in range(5)]
    queued = await base.add_many(contents)
    await base.flush()

    assert queued == 5
    assert await _texts_in_id_order(store, tenant) == contents


async def test_aclose_drains_pending_to_postgres_integration(store, tenant):
    base = _make_base(store, tenant)
    await base.add("drained on close", reference_frame=_rf("close goal"))
    await base.aclose()  # no explicit flush — aclose must drain

    texts = await _texts_in_id_order(store, tenant)
    assert texts == ["drained on close"]


# ---------------------------------------------------------------------------
# Durability: the data-loss window is closed
# ---------------------------------------------------------------------------


async def test_pending_row_recovered_after_crash_integration(store, tenant):
    """Simulate a crash: the inbox row was committed (acked) but the process
    died before the worker persisted it. A fresh MemoryBase over the same DB
    must pick it up and persist — nothing acked is lost."""
    await store.enqueue_inbox(
        tenant, AGENT_ID, "survived the crash", None, _rf("crash goal").to_dict()
    )
    assert await store.list_action_ids(tenant, agent_id=AGENT_ID) == []

    base = _make_base(store, tenant)  # fresh instance = "restarted process"
    await base.flush()
    assert await _texts_in_id_order(store, tenant) == ["survived the crash"]


async def test_stuck_processing_row_recovered_integration(store, tenant):
    """A row claimed by a worker that then died stays 'processing'. The STM
    crash-recovery sweep resets it and a new worker persists it."""
    from pesto_core.short_term import ShortTermMemory

    await store.enqueue_inbox(
        tenant, AGENT_ID, "orphaned in processing", None, _rf("stuck").to_dict()
    )
    await store.claim_inbox_batch(tenant, AGENT_ID, 10)  # now 'processing', no worker
    assert await store.list_action_ids(tenant, agent_id=AGENT_ID) == []

    base = _make_base(store, tenant)
    # stuck_timeout_seconds=0 → recovery reclaims the orphaned row immediately.
    stm = ShortTermMemory(
        base.encoder,
        base.long_term_memory,
        base.embedder,
        rf_generator=base._generate_rf,
        stuck_timeout_seconds=0,
    )
    await stm.flush()
    assert await _texts_in_id_order(store, tenant) == ["orphaned in processing"]


async def test_old_worker_failure_retry_cannot_fail_reclaimed_row(store, tenant):
    """A retained id must not let worker A fail worker B's reclaimed claim."""
    from pesto_core.document.decompose import SplitResult
    from pesto_core.short_term import ShortTermMemory

    entered, release = asyncio.Event(), asyncio.Event()

    async def bad_splitter(*args):
        raise RuntimeError("synthetic private split failure")

    async def slow_splitter(*args):
        entered.set()
        await release.wait()
        return SplitResult(ReferenceFrame(), [])

    async def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic private storage failure")

    ltm = SimpleNamespace(store=store, tenant_id=tenant, agent_id=AGENT_ID)
    encoder = SimpleNamespace(encode=AsyncMock(return_value=None))
    old = ShortTermMemory(encoder, ltm, object(), splitter=bad_splitter)
    new = ShortTermMemory(
        encoder, ltm, object(), splitter=slow_splitter, stuck_timeout_seconds=0
    )
    inbox_id = await store.enqueue_inbox(
        tenant, AGENT_ID, "synthetic reclaimed document", None, kind="document"
    )
    original_fail = store.fail_inbox
    store.fail_inbox = unavailable
    try:
        with pytest.raises(RuntimeError, match="status update unconfirmed"):
            await old.flush()
    finally:
        store.fail_inbox = original_fail

    drain = asyncio.create_task(new.flush())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await old.flush()  # retries A's retained failure after B's reclaim
        async with store._engine.connect() as conn:
            status = (
                await conn.execute(
                    text("SELECT status FROM memory_inbox WHERE id = :id"),
                    {"id": inbox_id},
                )
            ).scalar_one()
        assert status == "processing"
        assert not old._unconfirmed_failures
    finally:
        release.set()
        await drain
    encoder.encode.assert_awaited_once()
    assert await store.count_inflight_inbox(tenant, AGENT_ID) == 0


@pytest.mark.parametrize("terminal", ["complete", "fail"])
async def test_active_old_worker_cannot_terminate_reclaimed_row(
    store, tenant, terminal
):
    """Recovery can overlap live work: both terminal paths must be fenced."""
    from pesto_core.document.decompose import SplitResult
    from pesto_core.short_term import ShortTermMemory

    old_entered, old_release = asyncio.Event(), asyncio.Event()
    new_entered, new_release = asyncio.Event(), asyncio.Event()

    async def old_splitter(*args):
        old_entered.set()
        await old_release.wait()
        if terminal == "fail":
            raise RuntimeError("synthetic old-owner failure")
        return SplitResult(ReferenceFrame(), [])

    async def new_splitter(*args):
        new_entered.set()
        await new_release.wait()
        return SplitResult(ReferenceFrame(), [])

    ltm = SimpleNamespace(store=store, tenant_id=tenant, agent_id=AGENT_ID)
    encoder = SimpleNamespace(encode=AsyncMock(return_value=None))
    old = ShortTermMemory(encoder, ltm, object(), splitter=old_splitter)
    new = ShortTermMemory(
        encoder, ltm, object(), splitter=new_splitter, stuck_timeout_seconds=0
    )
    inbox_id = await store.enqueue_inbox(
        tenant,
        AGENT_ID,
        "This is a synthetic concurrency document.",
        None,
        kind="document",
    )
    old_drain = asyncio.create_task(old.flush())
    new_drain = None
    try:
        await asyncio.wait_for(old_entered.wait(), 5)
        new_drain = asyncio.create_task(new.flush())
        await asyncio.wait_for(new_entered.wait(), 5)
        old_release.set()
        await asyncio.wait_for(old_drain, 5)
        async with store._engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT status, attempts FROM memory_inbox WHERE id = :id"),
                    {"id": inbox_id},
                )
            ).one()
        assert row.status == "processing"
        assert row.attempts == 2
        assert not old._unconfirmed_failures
    finally:
        old_release.set()
        new_release.set()
        await old_drain
        if new_drain is not None:
            await new_drain
    assert await store.count_inflight_inbox(tenant, AGENT_ID) == 0
