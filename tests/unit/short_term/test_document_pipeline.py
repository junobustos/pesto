"""Document decomposition through the durable worker (ADR-009 / LIT-042) — unit tests.

A document is enqueued as a ``kind='document'`` work item; the worker decomposes
it one level per claim, persisting atomic leaves and self-enqueuing internal
nodes' children (threading the parent's reference frame + prose gist as
context). Leaves persist their canonical self-contained ``text`` (falling back
to raw content), guarded by a deterministic fragment heuristic. A FakeInboxStore
stands in for Postgres and a FakeSplitter for the LLM, so the recursion is
exercised deterministically.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from functools import partial

import pytest
from loguru import logger

from pesto_core.document.decompose import SplitResult
from pesto_core.document.splitter import llm_split
from pesto_core.memory_base.schemas import MemoryProvenance
from pesto_core.reference_frame.schemas import ReferenceFrame
from pesto_core.short_term import ShortTermMemory


def _rf(field: str = "doc") -> ReferenceFrame:
    return ReferenceFrame(field=field)


class FakeInboxStore:
    """Document-aware in-memory InboxStorage (kind + depth)."""

    def __init__(self) -> None:
        self.rows: dict[int, dict] = {}
        self._ids = itertools.count(1)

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
                "kind": r["kind"],
                "depth": r["depth"],
                "session_id": r["session_id"],
                "source": r["source"],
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
        return 0

    async def count_pending_inbox(self, tenant_id, agent_id) -> int:
        return sum(1 for r in self.rows.values() if r["status"] == "pending")


class FakeLTM:
    def __init__(self, store) -> None:
        self.store = store
        self.tenant_id = "t"
        self.agent_id = "a"


class FakeEncoder:
    def __init__(self) -> None:
        self.encoded: list[str] = []

    async def encode(
        self, memory, long_term_memory, embedder, *, namespace_id=None, topic_id=None
    ):
        await asyncio.sleep(0)
        self.encoded.append(memory.action)


class FakeSplitter:
    """Maps content -> SplitResult; records (content, parent_rf, parent_gist)."""

    def __init__(self, tree: dict[str, SplitResult]) -> None:
        self.tree = tree
        self.calls: list[tuple[str, ReferenceFrame | None, str | None]] = []

    async def __call__(self, content, parent_rf, parent_gist):
        self.calls.append((content, parent_rf, parent_gist))
        return self.tree.get(content, SplitResult(ReferenceFrame(), []))


def _make_stm(splitter, *, store=None, max_doc_depth=4):
    store = store or FakeInboxStore()
    encoder = FakeEncoder()
    stm = ShortTermMemory(
        encoder,
        FakeLTM(store),
        embedder=object(),
        splitter=splitter,
        max_doc_depth=max_doc_depth,
        retry_backoff_base=0.01,
    )
    return stm, encoder, store


# ---------------------------------------------------------------------------


async def test_document_decomposes_into_atomic_leaves_only():
    gist = _rf(field="report")
    splitter = FakeSplitter(
        {
            "doc": SplitResult(gist, ["sec A", "sec B"]),
            "sec A": SplitResult(_rf(), ["fact 1", "fact 2"]),
            "sec B": SplitResult(_rf(), []),  # atomic section
            "fact 1": SplitResult(_rf(), []),
            "fact 2": SplitResult(_rf(), []),
        }
    )
    stm, encoder, store = _make_stm(splitter)

    await stm.add_document("doc")
    await stm.flush()

    # Only atomic leaves are persisted — internal nodes ("doc", "sec A") are not.
    assert set(encoder.encoded) == {"sec B", "fact 1", "fact 2"}
    assert "doc" not in encoder.encoded
    assert "sec A" not in encoder.encoded
    assert store.rows == {}  # the whole tree drained


async def test_leaf_persists_canonical_text_when_provided():
    splitter = FakeSplitter(
        {
            "doc": SplitResult(_rf(), ["Library Tools"]),
            "Library Tools": SplitResult(
                _rf(), [], text="Alex Example led the migration to Library Tools."
            ),
        }
    )
    stm, encoder, store = _make_stm(splitter)

    await stm.add_document("doc")
    await stm.flush()

    # The canonical rewrite is what lands, not the raw fragment.
    assert encoder.encoded == ["Alex Example led the migration to Library Tools."]


async def test_leaf_falls_back_to_raw_content_without_canonical_text():
    splitter = FakeSplitter({"a single fact": SplitResult(_rf(), [])})
    stm, encoder, store = _make_stm(splitter)

    await stm.add_document("a single fact")
    await stm.flush()

    assert encoder.encoded == ["a single fact"]


async def test_children_inherit_parent_rf_and_gist_as_context():
    gist_rf = _rf(field="report")
    splitter = FakeSplitter(
        {
            "doc": SplitResult(gist_rf, ["sec A"], gist="A quarterly report."),
            "sec A": SplitResult(_rf(), []),
        }
    )
    stm, encoder, store = _make_stm(splitter)

    await stm.add_document("doc")
    await stm.flush()

    # The root "doc" is decomposed with no parent; its child "sec A" must be
    # decomposed WITH the root's RF *and prose gist* threaded through the queue.
    assert ("doc", None, None) in splitter.calls
    assert ("sec A", gist_rf, "A quarterly report.") in splitter.calls


async def test_document_provenance_applies_to_every_leaf():
    """ADR-017: document-level provenance rides the self-enqueued children
    and lands on every persisted leaf."""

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

    splitter = FakeSplitter(
        {
            "doc": SplitResult(_rf(), ["sec A", "sec B"]),
            "sec A": SplitResult(_rf(), ["fact 1"]),
            "sec B": SplitResult(_rf(), []),
            "fact 1": SplitResult(_rf(), []),
        }
    )
    store = FakeInboxStore()
    encoder = CapturingEncoder()
    stm = ShortTermMemory(
        encoder,
        FakeLTM(store),
        embedder=object(),
        splitter=splitter,
        retry_backoff_base=0.01,
    )
    prov = MemoryProvenance(source_type="imported", source_id="q3-report.pdf")

    await stm.add_document("doc", provenance=prov)
    await stm.flush()

    assert {m.action for m in encoder.memories} == {"sec B", "fact 1"}
    for mem in encoder.memories:
        assert mem.provenance is not None
        assert mem.provenance.source_type == "imported"
        assert mem.provenance.source_id == "q3-report.pdf"


async def test_legacy_plain_rf_context_rows_still_process():
    # In-flight rows enqueued before LIT-042 carry a plain RF dict as context
    # (no {"rf": ..., "gist": ...} envelope); they must still decompose.
    legacy_rf = _rf(field="report")
    splitter = FakeSplitter({"legacy leaf": SplitResult(_rf(), [])})
    stm, encoder, store = _make_stm(splitter)

    await store.enqueue_inbox(
        "t",
        "a",
        "legacy leaf",
        None,
        reference_frame=legacy_rf.to_dict(),
        kind="document",
        depth=1,
    )
    await stm.flush()

    assert encoder.encoded == ["legacy leaf"]
    assert splitter.calls == [("legacy leaf", legacy_rf, None)]
    assert store.rows == {}


async def test_fragment_shaped_leaf_persists_but_warns():
    splitter = FakeSplitter({"doc": SplitResult(_rf(), ["Library Tools"])})
    stm, encoder, store = _make_stm(splitter)

    messages: list[str] = []
    # CLI tests call logger.disable("pesto_core") (cli/app.py) and loguru's
    # disable is global + sticky — re-enable so the warning is observable.
    logger.enable("pesto_core")
    handler_id = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        await stm.add_document("doc")
        await stm.flush()
    finally:
        logger.remove(handler_id)

    # The guard never blocks ingestion — it flags prompt regressions loudly.
    assert encoder.encoded == ["Library Tools"]
    assert any("fragment-shaped" in m for m in messages)


async def test_atomic_document_persists_a_single_memory():
    splitter = FakeSplitter({"a single fact": SplitResult(_rf(), [])})
    stm, encoder, store = _make_stm(splitter)

    await stm.add_document("a single fact")
    await stm.flush()

    assert encoder.encoded == ["a single fact"]


async def test_malformed_split_materializes_original_with_recovered_frame():
    content = "The saffron-blue access badge is stored in locker 23 at the greenhouse."
    recovered = ReferenceFrame(
        entities=["saffron-blue access badge", "locker 23", "greenhouse"],
        field="personal",
    )

    class RecoveryLLM:
        def __init__(self):
            self.calls = 0

        async def generate(self, prompt, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(
                    {
                        "atomic": False,
                        "reference_frame": "invalid",
                        "children": ["Untrusted child."],
                        "text": "Untrusted rewrite.",
                    }
                )
            return json.dumps(recovered.to_dict())

    class CapturingEncoder(FakeEncoder):
        async def encode(self, memory, *args, **kwargs):
            self.reference_frame = memory.reference_frame
            await super().encode(memory, *args, **kwargs)

    client = RecoveryLLM()
    store = FakeInboxStore()
    encoder = CapturingEncoder()
    stm = ShortTermMemory(
        encoder,
        FakeLTM(store),
        embedder=object(),
        splitter=partial(llm_split, llm_client=client),
        retry_backoff_base=0.01,
    )

    await stm.add_document(content)
    await stm.flush()

    assert encoder.encoded == [content]
    assert encoder.reference_frame == recovered
    assert client.calls == 2
    assert store.rows == {}


async def test_max_doc_depth_caps_recursion_and_keeps_canonical_text():
    # A splitter that would recurse forever (every node yields one child) but
    # always offers a canonical rendering — the depth-capped leaf must use it.
    class Forever:
        async def __call__(self, content, parent_rf, parent_gist):
            return SplitResult(
                _rf(), [content + ".child"], text=f"Canonical: {content}."
            )

    stm, encoder, store = _make_stm(Forever(), max_doc_depth=1)
    await stm.add_document("root")
    await stm.flush()  # must terminate, not hang

    # depth 0 "root" splits; its depth-1 child is force-atomic and persists the
    # self-contained rendering, not the raw blob.
    assert encoder.encoded == ["Canonical: root.child."]
    assert store.rows == {}


async def test_blank_atomic_leaf_is_not_persisted():
    splitter = FakeSplitter({})  # unknown content -> atomic, empty
    stm, encoder, store = _make_stm(splitter)

    await stm.add_document("   ")
    await stm.flush()

    assert encoder.encoded == []  # nothing to embed
    assert store.rows == {}  # row still completed, queue drained


async def test_document_row_fails_when_no_splitter_configured():
    store = FakeInboxStore()
    stm = ShortTermMemory(
        FakeEncoder(),
        FakeLTM(store),
        embedder=object(),
        splitter=None,
        retry_backoff_base=0.01,
    )
    await stm.add_document("doc")
    await stm.flush()

    # The row is retained as 'failed', not retried forever or silently dropped.
    [row] = list(store.rows.values())
    assert row["status"] == "failed"
    assert "splitter" in row["error"]


async def test_add_document_requires_a_store():
    # No-store mode: no inbox, so document ingestion is unsupported.
    stm = ShortTermMemory(FakeEncoder(), _NoStoreLTM(), embedder=object())
    try:
        await stm.add_document("doc")
        raised = False
    except RuntimeError:
        raised = True
    assert raised


class _NoStoreLTM:
    store = None
    tenant_id = "t"
    agent_id = "a"


@pytest.mark.parametrize("kind", ["document", "memory"])
async def test_unexpected_row_failure_is_private_and_remaining_rows_drain(kind):
    secret = "synthetic-sensitive-error-detail"

    async def splitter(content, parent_rf, parent_gist):
        if content == "bad":
            raise RuntimeError(secret)
        return SplitResult(ReferenceFrame(), [])

    stm, encoder, store = _make_stm(splitter)
    stm._claim_batch_size = 2
    bad = await store.enqueue_inbox(
        "t",
        "a",
        "bad",
        None,
        kind=kind,
        reference_frame=None if kind == "document" else {"goals": {secret: 1}},
    )
    await store.enqueue_inbox("t", "a", "next", None, kind="document")
    await store.enqueue_inbox("t", "a", "later batch", None, kind="document")
    messages = []
    logger.enable("pesto_core")
    handler = logger.add(lambda message: messages.append(str(message)))
    try:
        await asyncio.wait_for(stm.flush(), timeout=1)
    finally:
        logger.remove(handler)

    assert encoder.encoded == ["next", "later batch"]
    assert set(store.rows) == {bad}
    assert store.rows[bad]["status"] == "failed"
    assert "processing failed" in store.rows[bad]["error"]
    assert secret not in store.rows[bad]["error"]
    assert secret not in "".join(messages)
    assert stm._worker_task is None


async def test_failure_status_write_error_does_not_strand_peers():
    async def splitter(content, parent_rf, parent_gist):
        if content == "bad":
            raise RuntimeError("synthetic private input")
        return SplitResult(ReferenceFrame(), [])

    stm, encoder, store = _make_stm(splitter)
    bad = await store.enqueue_inbox("t", "a", "bad", None, kind="document")
    await store.enqueue_inbox("t", "a", "good", None, kind="document")

    async def unavailable(inbox_id, error, *, claim_generation):
        raise RuntimeError("synthetic private store error")

    original_fail = store.fail_inbox
    store.fail_inbox = unavailable
    with pytest.raises(
        RuntimeError, match="Inbox failure status update unconfirmed"
    ) as exc:
        await asyncio.wait_for(stm.flush(), timeout=1)

    assert encoder.encoded == ["good"]
    assert store.rows[bad]["status"] == "processing"
    assert "synthetic private" not in str(exc.value)
    assert exc.value.__cause__ is None
    # Repeated drains and shutdown must not silently acknowledge the owned row.
    with pytest.raises(RuntimeError, match="Inbox failure status update unconfirmed"):
        await asyncio.wait_for(stm.flush(), timeout=1)
    with pytest.raises(RuntimeError, match="Inbox failure status update unconfirmed"):
        await asyncio.wait_for(stm.aclose(), timeout=1)

    # Storage recovery is sufficient on the same instance: no timeout, sweeping
    # another worker's rows, re-encoding, or new ShortTermMemory is required.
    store.fail_inbox = original_fail
    await asyncio.wait_for(stm.flush(), timeout=1)
    assert store.rows[bad]["status"] == "failed"
    assert encoder.encoded == ["good"]
    await asyncio.wait_for(stm.aclose(), timeout=1)
    assert stm._worker_task is None


@pytest.mark.parametrize("cancel_during", ["splitter", "fail_inbox"])
async def test_worker_cancellation_propagates_and_reaps_rf_tasks(cancel_during):
    rf_started = asyncio.Event()
    entered = asyncio.Event()
    rf_tasks = []
    failure_calls = []

    async def generate_rf(content):
        rf_tasks.append(asyncio.current_task())
        rf_started.set()
        await asyncio.Event().wait()

    async def splitter(content, parent_rf, parent_gist):
        await rf_started.wait()
        if cancel_during == "fail_inbox":
            raise RuntimeError("synthetic unexpected error")
        entered.set()
        await asyncio.Event().wait()

    stm, encoder, store = _make_stm(splitter)
    stm._rf_generator = generate_rf
    await store.enqueue_inbox("t", "a", "document", None, kind="document")
    await store.enqueue_inbox("t", "a", "memory", None)

    async def fail_inbox(inbox_id, error, *, claim_generation):
        failure_calls.append(inbox_id)
        entered.set()
        await asyncio.Event().wait()

    store.fail_inbox = fail_inbox
    stm._ensure_worker()
    worker = stm._worker_task
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        assert encoder.encoded == []
        assert failure_calls == ([1] if cancel_during == "fail_inbox" else [])
        assert all(row["status"] == "processing" for row in store.rows.values())
        assert all(task.done() and task.cancelled() for task in rf_tasks)
    finally:
        # Keep the RED test from leaking the tasks it proves are orphaned.
        worker.cancel()
        for task in rf_tasks:
            task.cancel()
        await asyncio.gather(worker, *rf_tasks, return_exceptions=True)
