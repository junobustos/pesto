"""Document ingestion integration tests: recursive decomposition → real Postgres.

Validates ADR-009 + LIT-042 end to end at the MemoryBase level against a real
store: a document enqueued as a work item is recursively decomposed by the
worker (self-enqueuing through the durable queue) into atomic leaf memories
that land in Postgres — persisting each leaf's canonical self-contained text
and threading the parent's reference frame + prose gist through real queue
rows. The LLM splitter is replaced with a deterministic fake so the tree is
fixed; everything else (worker, inbox, encode, store) is real. Skipped if
DATABASE_URL unset.
"""

import os
import uuid

import pytest
import pytest_asyncio

from pesto_core.document.decompose import SplitResult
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


def _rf(goal: str = "g") -> ReferenceFrame:
    return ReferenceFrame(goals=[goal], temporal_scope=["past"], field="work")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    return f"test_docpipe_{uuid.uuid4().hex[:8]}"


def _make_base(store, tenant, tree, calls=None) -> MemoryBase:
    """MemoryBase wired to a deterministic splitter driven by ``tree``.

    ``calls``, when given, records ``(content, parent_gist)`` so tests can
    assert context threading through real queue rows.
    """
    base = MemoryBase(
        FakeEmbedder384(), store=store, tenant_id=tenant, agent_id=AGENT_ID
    )

    async def fake_split(content, parent_rf, parent_gist):
        if calls is not None:
            calls.append((content, parent_gist))
        return tree.get(content, SplitResult(ReferenceFrame(), []))

    base.short_term_memory._splitter = fake_split
    return base


async def _texts(store, tenant) -> list[str]:
    action_ids = await store.list_action_ids(tenant, agent_id=AGENT_ID)
    subgraphs = await store.get_action_subgraphs(tenant, sorted(action_ids))
    return [sg["action_text"] for sg in subgraphs]


async def test_document_persists_only_atomic_leaves_integration(store, tenant):
    tree = {
        "DOC": SplitResult(_rf("doc"), ["Section A text", "Section B text"]),
        "Section A text": SplitResult(_rf("a"), ["Fact about cats", "Fact about dogs"]),
        "Section B text": SplitResult(_rf("b"), []),  # atomic section
        "Fact about cats": SplitResult(_rf("cats"), []),
        "Fact about dogs": SplitResult(_rf("dogs"), []),
    }
    base = _make_base(store, tenant, tree)

    await base.add_document("DOC")
    await base.flush()

    texts = await _texts(store, tenant)
    # Only the atomic leaves are persisted; internal nodes are scaffolding.
    assert set(texts) == {"Section B text", "Fact about cats", "Fact about dogs"}
    assert "DOC" not in texts
    assert "Section A text" not in texts
    # The durable queue fully drained — no leaked rows.
    assert await store.count_pending_inbox(tenant, AGENT_ID) == 0


async def test_deep_recursion_drains_through_the_queue_integration(store, tenant):
    # A 3-level tree: every leaf must land, proving the self-enqueuing recursion
    # walks the whole tree through real Postgres rows.
    tree = {
        "ROOT": SplitResult(_rf(), ["L1-A", "L1-B"]),
        "L1-A": SplitResult(_rf(), ["leaf-1", "leaf-2"]),
        "L1-B": SplitResult(_rf(), ["leaf-3"]),
        "leaf-1": SplitResult(_rf(), []),
        "leaf-2": SplitResult(_rf(), []),
        "leaf-3": SplitResult(_rf(), []),
    }
    base = _make_base(store, tenant, tree)

    await base.add_document("ROOT")
    await base.flush()

    texts = await _texts(store, tenant)
    assert set(texts) == {"leaf-1", "leaf-2", "leaf-3"}
    assert await store.count_pending_inbox(tenant, AGENT_ID) == 0


async def test_canonical_leaf_text_and_gist_thread_integration(store, tenant):
    # LIT-042: the persisted action text is the canonical rewrite (not the raw
    # fragment), and the parent's prose gist reaches the child through a real
    # queue row's context payload.
    tree = {
        "DOC": SplitResult(
            _rf("doc"), ["using vector search,"], gist="A resume about Alex."
        ),
        "using vector search,": SplitResult(
            _rf("leaf"), [], text="Alex Example built systems using vector search."
        ),
    }
    calls: list[tuple[str, str | None]] = []
    base = _make_base(store, tenant, tree, calls)

    await base.add_document("DOC")
    await base.flush()

    texts = await _texts(store, tenant)
    assert texts == ["Alex Example built systems using vector search."]
    assert "using vector search," not in texts
    assert ("using vector search,", "A resume about Alex.") in calls
    assert await store.count_pending_inbox(tenant, AGENT_ID) == 0


async def test_legacy_plain_rf_context_rows_still_process_integration(store, tenant):
    # A row enqueued before LIT-042 carries a plain RF dict as parent context
    # (no {"rf": ..., "gist": ...} envelope). It must decompose and persist.
    tree = {
        "legacy leaf": SplitResult(
            _rf("leaf"), [], text="A canonical rendering of the legacy leaf."
        ),
    }
    base = _make_base(store, tenant, tree)

    await store.enqueue_inbox(
        tenant,
        AGENT_ID,
        "legacy leaf",
        None,
        reference_frame=_rf("parent").to_dict(),
        kind="document",
        depth=1,
    )
    await base.flush()

    texts = await _texts(store, tenant)
    assert texts == ["A canonical rendering of the legacy leaf."]
    assert await store.count_pending_inbox(tenant, AGENT_ID) == 0
