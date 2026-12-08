"""add_events audit emission from the durable worker (LIT-039) — unit tests.

The worker writes one add_events row per persisted memory, carrying the
session_id/source threaded through the inbox row plus the encoder's audit info
(action_id, salience, links). Emission is best-effort: a missing store method
(older fakes) or a logging fault must never break the persist path.
"""

from __future__ import annotations

import asyncio
import itertools

from pesto_core.document.decompose import SplitResult
from pesto_core.memory_base.schemas import MemoryProvenance
from pesto_core.reference_frame.schemas import ReferenceFrame
from pesto_core.short_term import ShortTermMemory


class FakeInboxStore:
    """In-memory InboxStorage that also records log_add_event calls."""

    def __init__(self) -> None:
        self.rows: dict[int, dict] = {}
        self._ids = itertools.count(1)
        self.add_events: list[dict] = []
        self.raise_on_log = False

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
        return [dict(r) for r in pending]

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
        return 0

    async def count_pending_inbox(self, tenant_id, agent_id) -> int:
        return sum(1 for r in self.rows.values() if r["status"] == "pending")

    async def log_add_event(self, tenant_id, **kwargs) -> None:
        if self.raise_on_log:
            raise RuntimeError("audit table on fire")
        self.add_events.append({"tenant_id": tenant_id, **kwargs})


class FakeLTM:
    def __init__(self, store) -> None:
        self.store = store
        self.tenant_id = "t"
        self.agent_id = "a"


class FakeEncoder:
    """Returns the audit info dict the real encoder produces (LIT-039)."""

    def __init__(self, fail_times: int = 0) -> None:
        self.encoded: list[str] = []
        self._fail_times = fail_times
        self._ids = itertools.count(100)

    async def encode(
        self, memory, long_term_memory, embedder, *, namespace_id=None, topic_id=None
    ):
        await asyncio.sleep(0)
        if self._fail_times > 0:
            self._fail_times -= 1
            raise RuntimeError("boom")
        self.encoded.append(memory.action)
        return {
            "action_id": next(self._ids),
            "links_created": 2,
            "linked_action_ids": [7, 9],
            "salience": 0.6,
        }


def _make_stm(*, encoder=None, splitter=None):
    store = FakeInboxStore()
    encoder = encoder or FakeEncoder()
    stm = ShortTermMemory(
        encoder,
        FakeLTM(store),
        embedder=object(),
        splitter=splitter,
        retry_backoff_base=0.01,
        persist_attempts=2,
    )
    return stm, encoder, store


async def test_add_event_written_with_session_source_and_audit_info():
    stm, encoder, store = _make_stm()
    rf = ReferenceFrame(field="work", goals=["g"])

    await stm.add("hello", rf, session_id="sess-1", source="add_memory")
    await stm.flush()

    [event] = store.add_events
    assert event["tenant_id"] == "t"
    assert event["agent_id"] == "a"
    assert event["session_id"] == "sess-1"
    assert event["source"] == "add_memory"
    assert event["action_id"] == 100
    assert event["salience"] == 0.6
    assert event["links_created"] == 2
    assert event["linked_action_ids"] == [7, 9]
    assert event["rf"] == rf.to_dict()
    assert event["fragment"] is None
    assert isinstance(event["duration_ms"], int)


async def test_add_event_without_session_still_written():
    stm, encoder, store = _make_stm()

    await stm.add("no session", ReferenceFrame())
    await stm.flush()

    [event] = store.add_events
    assert event["session_id"] is None
    assert event["source"] is None
    assert event["provenance"] is None


async def test_add_event_snapshots_provenance():
    """ADR-017: the audit row snapshots the epistemic claim at persist time —
    it must survive later consolidation/archival of the actions row."""
    stm, encoder, store = _make_stm()
    prov = MemoryProvenance(source_type="told", source_id="user-7", confidence=0.4)

    await stm.add("the user said the deploy failed", provenance=prov)
    await stm.flush()

    [event] = store.add_events
    assert event["provenance"] == prov.model_dump()


async def test_document_leaf_event_carries_fragment_verdict_and_source():
    class AtomicSplitter:
        async def __call__(self, content, parent_rf, parent_gist):
            return SplitResult(ReferenceFrame(), [])

    stm, encoder, store = _make_stm(splitter=AtomicSplitter())

    # "Google ADK" is fragment-shaped (under min length) — verdict must be True.
    await stm.add_document("Google ADK", session_id="sess-2", source="add_documents")
    await stm.flush()

    [event] = store.add_events
    assert event["session_id"] == "sess-2"
    assert event["source"] == "add_documents"
    assert event["fragment"] is True


async def test_document_children_inherit_session_and_source():
    class SplitOnce:
        async def __call__(self, content, parent_rf, parent_gist):
            if content == "doc":
                return SplitResult(
                    ReferenceFrame(), ["A self-contained child fact of the doc."]
                )
            return SplitResult(ReferenceFrame(), [])

    stm, encoder, store = _make_stm(splitter=SplitOnce())

    await stm.add_document("doc", session_id="sess-3", source="add_documents")
    await stm.flush()

    # The leaf is the child, one level down — its event must still carry the
    # session/source from the original add_documents call.
    [event] = store.add_events
    assert event["session_id"] == "sess-3"
    assert event["source"] == "add_documents"
    assert event["fragment"] is False


async def test_failed_persist_writes_no_add_event():
    stm, encoder, store = _make_stm(encoder=FakeEncoder(fail_times=10))

    await stm.add("doomed", ReferenceFrame())
    await stm.flush()

    assert store.add_events == []
    [row] = store.rows.values()
    assert row["status"] == "failed"


async def test_logging_fault_never_breaks_the_persist_path():
    stm, encoder, store = _make_stm()
    store.raise_on_log = True

    await stm.add("resilient", ReferenceFrame())
    await stm.flush()

    assert encoder.encoded == ["resilient"]
    assert store.rows == {}  # completed despite the audit fault


class LegacyInboxStore(FakeInboxStore):
    """An older store implementation with no log_add_event method."""

    log_add_event = None


async def test_store_without_log_add_event_is_tolerated():
    store = LegacyInboxStore()
    encoder = FakeEncoder()
    stm = ShortTermMemory(
        encoder,
        FakeLTM(store),
        embedder=object(),
        retry_backoff_base=0.01,
    )

    await stm.add("old store", ReferenceFrame())
    await stm.flush()

    assert encoder.encoded == ["old store"]
    assert store.rows == {}
