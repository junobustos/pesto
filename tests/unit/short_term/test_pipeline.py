"""ShortTermMemory durable write pipeline (ADR-008) — unit tests.

A FakeInboxStore stands in for Postgres (in-memory rows implementing the
InboxStorage methods), so the worker's claim → RF-generate → persist →
complete/fail loop is exercised deterministically without a DB. Real-Postgres
durability and crash recovery live in test_pipeline_integration.py.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest

from pesto_core.memory_base.schemas import MemoryProvenance
from pesto_core.reference_frame.schemas import ReferenceFrame
from pesto_core.short_term import ShortTermMemory


def _rf(goal: str = "g") -> ReferenceFrame:
    return ReferenceFrame(goals=[goal], temporal_scope=["past"], field="personal")


class FakeInboxStore:
    """In-memory InboxStorage: FIFO claim, complete deletes, fail retains."""

    def __init__(self) -> None:
        self.rows: dict[int, dict] = {}
        self._ids = itertools.count(1)
        self.recover_calls = 0

    async def enqueue_inbox(
        self,
        tenant_id,
        agent_id,
        content,
        namespace_id,
        reference_frame=None,
        *,
        kind="memory",
        depth=0,
        session_id=None,
        source=None,
        provenance=None,
        topic_id=None,
    ) -> int:
        await asyncio.sleep(0)
        i = next(self._ids)
        self.rows[i] = {
            "id": i,
            "content": content,
            "reference_frame": reference_frame,
            "namespace_id": namespace_id,
            "kind": kind,
            "depth": depth,
            "session_id": session_id,
            "source": source,
            "provenance": provenance,
            "topic_id": topic_id,
            "status": "pending",
        }
        return i

    async def claim_inbox_batch(self, tenant_id, agent_id, limit) -> list[dict]:
        await asyncio.sleep(0)
        pending = sorted(
            (r for r in self.rows.values() if r["status"] == "pending"),
            key=lambda r: r["id"],
        )[:limit]
        for r in pending:
            r["status"] = "processing"
            r["claim_generation"] = r.get("claim_generation", 0) + 1
        return [
            {
                "id": r["id"],
                "claim_generation": r["claim_generation"],
                "content": r["content"],
                "reference_frame": r["reference_frame"],
                "namespace_id": r["namespace_id"],
                "provenance": r["provenance"],
                "topic_id": r.get("topic_id"),
            }
            for r in pending
        ]

    async def complete_inbox(self, inbox_id, *, claim_generation) -> bool:
        row = self.rows.get(inbox_id)
        if (
            not row
            or row["status"] != "processing"
            or row["claim_generation"] != claim_generation
        ):
            return False
        del self.rows[inbox_id]
        return True

    async def fail_inbox(self, inbox_id, error, *, claim_generation) -> bool:
        row = self.rows.get(inbox_id)
        if (
            not row
            or row["status"] != "processing"
            or row["claim_generation"] != claim_generation
        ):
            return False
        row["status"] = "failed"
        row["error"] = error
        return True

    async def recover_stuck_inbox(self, tenant_id, agent_id, older_than_seconds) -> int:
        self.recover_calls += 1
        return 0

    async def count_pending_inbox(self, tenant_id, agent_id) -> int:
        return sum(1 for r in self.rows.values() if r["status"] == "pending")


class FakeLTM:
    """Minimal long_term_memory: STM reads store/tenant/agent off it."""

    def __init__(self, store) -> None:
        self.store = store
        self.tenant_id = "t"
        self.agent_id = "a"


class FakeEncoder:
    def __init__(self, *, gate=None, fail_counts=None) -> None:
        self.encoded: list[tuple[str, str | None, ReferenceFrame]] = []
        self.attempts: dict[str, int] = {}
        self.in_flight = 0
        self.max_in_flight = 0
        self._gate = gate
        self._fail_counts = fail_counts or {}

    async def encode(
        self, memory, long_term_memory, embedder, *, namespace_id=None, topic_id=None
    ):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)
            if self._gate is not None:
                await self._gate.wait()
            a = memory.action
            self.attempts[a] = self.attempts.get(a, 0) + 1
            if self.attempts[a] <= self._fail_counts.get(a, 0):
                raise RuntimeError(f"injected failure for {a!r}")
            self.encoded.append((a, namespace_id, memory.reference_frame))
        finally:
            self.in_flight -= 1


def _make_stm(encoder=None, *, store=None, rf_generator=None, **kwargs):
    encoder = encoder or FakeEncoder()
    store = store or FakeInboxStore()
    kwargs.setdefault("retry_backoff_base", 0.01)
    stm = ShortTermMemory(
        encoder,
        FakeLTM(store),
        embedder=object(),
        rf_generator=rf_generator,
        **kwargs,
    )
    return stm, encoder, store


# ---------------------------------------------------------------------------
# Fast-ack + durability of the enqueue
# ---------------------------------------------------------------------------


async def test_add_enqueues_durably_before_persist():
    gate = asyncio.Event()
    stm, encoder, store = _make_stm(FakeEncoder(gate=gate))

    await stm.add("mem one", _rf())
    # Durable row exists immediately; persist hasn't happened yet.
    assert len(store.rows) == 1
    assert encoder.encoded == []

    gate.set()
    await stm.flush()
    assert [a for a, _, _ in encoder.encoded] == ["mem one"]
    assert store.rows == {}  # completed rows are deleted


async def test_flush_drains_all_and_is_noop_when_idle():
    stm, encoder, store = _make_stm()
    for i in range(5):
        await stm.add(f"m{i}", _rf())
    await stm.flush()
    assert [a for a, _, _ in encoder.encoded] == [f"m{i}" for i in range(5)]
    await stm.flush()  # idle → returns immediately


# ---------------------------------------------------------------------------
# Ordering: parallel RF generation, serial FIFO persistence
# ---------------------------------------------------------------------------


async def test_persist_is_fifo_by_inbox_id():
    stm, encoder, store = _make_stm()
    for i in range(6):
        await stm.add(f"m{i}", _rf())
    await stm.flush()
    assert [a for a, _, _ in encoder.encoded] == [f"m{i}" for i in range(6)]


async def test_persistence_is_never_concurrent():
    stm, encoder, store = _make_stm()
    await asyncio.gather(*(stm.add(f"m{i}", _rf()) for i in range(10)))
    await stm.flush()
    assert encoder.max_in_flight == 1
    assert len(encoder.encoded) == 10


async def test_rf_generation_is_parallel_but_bounded():
    counter = {"in": 0, "max": 0}

    async def rf_gen(action):
        counter["in"] += 1
        counter["max"] = max(counter["max"], counter["in"])
        try:
            await asyncio.sleep(0.03)
            return _rf(action)
        finally:
            counter["in"] -= 1

    stm, encoder, store = _make_stm(rf_generator=rf_gen, rf_concurrency=2)
    for i in range(6):
        await stm.add(f"m{i}")  # no RF → generated
    await stm.flush()
    assert counter["max"] == 2


# ---------------------------------------------------------------------------
# Reference frames: supplied vs generated
# ---------------------------------------------------------------------------


async def test_supplied_rf_is_used_verbatim_and_skips_generator():
    calls = []

    async def rf_gen(action):
        calls.append(action)
        return _rf("generated")

    stm, encoder, store = _make_stm(rf_generator=rf_gen)
    await stm.add("explicit", _rf("supplied"))
    await stm.flush()
    assert calls == []
    [(_, _, rf)] = encoder.encoded
    assert rf.goals == ["supplied"]


async def test_missing_rf_is_generated():
    async def rf_gen(action):
        return _rf(f"for {action}")

    stm, encoder, store = _make_stm(rf_generator=rf_gen)
    await stm.add("bare")
    await stm.flush()
    [(_, _, rf)] = encoder.encoded
    assert rf.goals == ["for bare"]


async def test_rf_generation_failure_persists_empty_rf():
    async def rf_gen(action):
        raise RuntimeError("llm down")

    stm, encoder, store = _make_stm(rf_generator=rf_gen)
    await stm.add("doomed rf")
    await stm.flush()
    [(_, _, rf)] = encoder.encoded
    assert rf.to_dict() == ReferenceFrame().to_dict()


# ---------------------------------------------------------------------------
# Failure handling: persist failure marks the row failed, queue continues
# ---------------------------------------------------------------------------


async def test_persist_retries_then_succeeds():
    encoder = FakeEncoder(fail_counts={"flaky": 2})
    stm, _, store = _make_stm(encoder, persist_attempts=3)
    await stm.add("flaky", _rf())
    await stm.flush()
    assert encoder.attempts["flaky"] == 3
    assert store.rows == {}  # completed


async def test_persist_failure_marks_failed_and_continues():
    encoder = FakeEncoder(fail_counts={"poison": 99})
    stm, _, store = _make_stm(encoder, persist_attempts=3)
    await stm.add("poison", _rf())
    await stm.add("survivor", _rf())
    await stm.flush()
    assert [a for a, _, _ in encoder.encoded] == ["survivor"]
    # Poison row retained as 'failed' (recoverable), not deleted.
    failed = [r for r in store.rows.values() if r["status"] == "failed"]
    assert len(failed) == 1 and failed[0]["content"] == "poison"


# ---------------------------------------------------------------------------
# Worker lifecycle + crash recovery + recent buffer
# ---------------------------------------------------------------------------


async def test_worker_exits_idle_and_restarts_on_next_add():
    stm, encoder, store = _make_stm()
    await stm.add("first", _rf())
    await stm.flush()
    assert stm._worker_task is None
    await stm.add("second", _rf())
    await stm.flush()
    assert [a for a, _, _ in encoder.encoded] == ["first", "second"]


async def test_worker_runs_crash_recovery_once():
    stm, encoder, store = _make_stm()
    await stm.add("a", _rf())
    await stm.flush()
    await stm.add("b", _rf())
    await stm.flush()
    assert store.recover_calls == 1  # once per instance, not per worker spawn


async def test_aclose_drains_then_rejects():
    stm, encoder, store = _make_stm()
    await stm.add("last", _rf())
    await stm.aclose()
    assert [a for a, _, _ in encoder.encoded] == ["last"]
    with pytest.raises(RuntimeError):
        await stm.add("nope", _rf())


async def test_recent_buffer_bounded_keeps_newest():
    stm, encoder, store = _make_stm(recent_maxlen=3)
    for i in range(5):
        await stm.add(f"m{i}", _rf())
    await stm.flush()
    assert [m.action for m in stm.recent] == ["m2", "m3", "m4"]


async def test_namespace_id_flows_through_to_encoder():
    stm, encoder, store = _make_stm()
    await stm.add("scoped", _rf(), namespace_id="ns-1")
    await stm.flush()
    [(_, ns, _)] = encoder.encoded
    assert ns == "ns-1"


async def test_provenance_rides_row_and_reaches_encoder():
    """ADR-017: the provenance payload is serialized onto the durable row and
    reconstructed on the Memory the encoder receives (and the store persists
    verbatim). Adds without provenance carry None end to end."""

    class CapturingEncoder(FakeEncoder):
        def __init__(self) -> None:
            super().__init__()
            self.memories = []

        async def encode(
            self,
            memory,
            long_term_memory,
            embedder,
            *,
            namespace_id=None,
            topic_id=None,
        ):
            self.memories.append(memory)
            await super().encode(
                memory, long_term_memory, embedder, namespace_id=namespace_id
            )

    encoder = CapturingEncoder()
    stm, _, store = _make_stm(encoder)
    prov = MemoryProvenance(source_type="sensor", source_id="lidar-1", evidence_count=4)
    await stm.add("obstacle two meters ahead", _rf(), provenance=prov)
    await stm.add("no provenance supplied", _rf())
    await stm.flush()

    with_prov, without_prov = encoder.memories
    assert with_prov.provenance is not None
    assert with_prov.provenance.source_type == "sensor"
    assert with_prov.provenance.source_id == "lidar-1"
    assert with_prov.provenance.evidence_count == 4
    assert without_prov.provenance is None


# ---------------------------------------------------------------------------
# No-store mode (demo / in-memory graph): synchronous, no inbox
# ---------------------------------------------------------------------------


async def test_no_store_mode_persists_synchronously():
    encoder = FakeEncoder()
    stm = ShortTermMemory(encoder, FakeLTM(None), embedder=object())
    await stm.add("sync", _rf())
    # No store → encoded inline, before any flush.
    assert [a for a, _, _ in encoder.encoded] == ["sync"]
    await stm.flush()  # no-op
