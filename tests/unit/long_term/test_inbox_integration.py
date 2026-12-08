"""Durable inbox store methods (ADR-008) — integration tests, real Postgres.

The inbox is the durable write queue: enqueue commits a raw row, the worker
claims rows in FIFO order, completes (deletes) on success or fails (keeps the
row), and stuck 'processing' rows are recovered after a crash. Skipped if
DATABASE_URL unset.
"""

import asyncio
import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    return f"test_inbox_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# enqueue / claim / complete
# ---------------------------------------------------------------------------


async def test_enqueue_returns_id_and_persists_pending(store, tenant):
    inbox_id = await store.enqueue_inbox(tenant, "default", "first memory", None)
    assert isinstance(inbox_id, int)
    assert await store.count_pending_inbox(tenant, "default") == 1


async def test_claim_returns_pending_in_fifo_id_order(store, tenant):
    ids = [
        await store.enqueue_inbox(tenant, "default", f"memory {i}", None)
        for i in range(5)
    ]
    claimed = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert [c["id"] for c in claimed] == ids
    assert [c["content"] for c in claimed] == [f"memory {i}" for i in range(5)]


async def test_claim_marks_processing_and_excludes_on_next_claim(store, tenant):
    await store.enqueue_inbox(tenant, "default", "only", None)
    first = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert len(first) == 1
    # Already 'processing' → a second claim sees nothing.
    second = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert second == []
    # count_pending counts only 'pending', not 'processing'.
    assert await store.count_pending_inbox(tenant, "default") == 0


async def test_complete_deletes_the_row(store, tenant):
    inbox_id = await store.enqueue_inbox(tenant, "default", "done soon", None)
    [claimed] = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert await store.complete_inbox(
        inbox_id, claim_generation=claimed["claim_generation"]
    )
    async with store._engine.connect() as conn:
        n = (
            await conn.execute(
                text("SELECT count(*) FROM memory_inbox WHERE id = :id"),
                {"id": inbox_id},
            )
        ).scalar_one()
    assert n == 0


async def test_concurrent_claims_take_disjoint_rows(store, tenant):
    """FOR UPDATE SKIP LOCKED: two simultaneous claimers never get the same row."""
    for i in range(10):
        await store.enqueue_inbox(tenant, "default", f"row {i}", None)
    a, b = await asyncio.gather(
        store.claim_inbox_batch(tenant, "default", limit=5),
        store.claim_inbox_batch(tenant, "default", limit=5),
    )
    ids_a = {c["id"] for c in a}
    ids_b = {c["id"] for c in b}
    assert ids_a.isdisjoint(ids_b)
    assert len(ids_a) + len(ids_b) == 10


# ---------------------------------------------------------------------------
# Ownership fencing
# ---------------------------------------------------------------------------


async def _rows(store, tenant):
    async with store._engine.connect() as conn:
        return (
            (
                await conn.execute(
                    text("SELECT * FROM memory_inbox WHERE tenant_id = :tenant"),
                    {"tenant": tenant},
                )
            )
            .mappings()
            .all()
        )


@pytest.mark.parametrize("terminal", ["complete", "fail"])
async def test_stale_claim_cannot_write_reclaimed_or_pending_row(
    store, tenant, terminal
):
    inbox_id = await store.enqueue_inbox(tenant, "default", "synthetic fence", None)
    first = (await store.claim_inbox_batch(tenant, "default", 1))[0]
    assert "claim_generation" in first

    async def finish(row):
        kwargs = {"claim_generation": row["claim_generation"]}
        if terminal == "complete":
            return await store.complete_inbox(inbox_id, **kwargs)
        return await store.fail_inbox(inbox_id, "synthetic failure", **kwargs)

    assert await store.recover_stuck_inbox(tenant, "default", 0) == 1
    assert await finish(first) is False
    second = (await store.claim_inbox_batch(tenant, "default", 1))[0]
    assert second["claim_generation"] > first["claim_generation"]
    assert await finish(first) is False
    assert (await _rows(store, tenant))[0]["status"] == "processing"
    assert await finish(second) is True
    assert await finish(second) is False


@pytest.mark.parametrize("terminal", ["complete", "fail"])
async def test_terminal_write_without_claim_is_rejected(store, tenant, terminal):
    inbox_id = await store.enqueue_inbox(tenant, "default", "synthetic unfenced", None)
    with pytest.raises(ValueError, match="claim_generation"):
        if terminal == "complete":
            await store.complete_inbox(inbox_id)
        else:
            await store.fail_inbox(inbox_id, "synthetic failure")
    assert (await _rows(store, tenant))[0]["status"] == "pending"


# ---------------------------------------------------------------------------
# fail / recover
# ---------------------------------------------------------------------------


async def test_fail_keeps_row_with_error_and_status(store, tenant):
    inbox_id = await store.enqueue_inbox(tenant, "default", "doomed", None)
    [claimed] = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert await store.fail_inbox(
        inbox_id, "boom", claim_generation=claimed["claim_generation"]
    )
    async with store._engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT status, error FROM memory_inbox WHERE id = :id"),
                {"id": inbox_id},
            )
        ).first()
    assert row is not None
    assert row[0] == "failed"
    assert row[1] == "boom"
    # Failed rows are not pending and not re-claimed.
    assert await store.claim_inbox_batch(tenant, "default", limit=10) == []


async def test_recover_stuck_resets_processing_to_pending(store, tenant):
    inbox_id = await store.enqueue_inbox(tenant, "default", "orphaned", None)
    await store.claim_inbox_batch(tenant, "default", limit=10)  # now 'processing'
    # older_than_seconds=0 → reclaim immediately (simulates a crashed worker).
    reset = await store.recover_stuck_inbox(tenant, "default", older_than_seconds=0)
    assert reset >= 1
    reclaimed = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert [c["id"] for c in reclaimed] == [inbox_id]


async def test_recover_leaves_fresh_processing_rows_alone(store, tenant):
    await store.enqueue_inbox(tenant, "default", "in flight", None)
    await store.claim_inbox_batch(tenant, "default", limit=10)
    # A high threshold must not reclaim a row that was just locked.
    reset = await store.recover_stuck_inbox(tenant, "default", older_than_seconds=3600)
    assert reset == 0


# ---------------------------------------------------------------------------
# scoping
# ---------------------------------------------------------------------------


async def test_claim_is_tenant_and_agent_scoped(store, tenant):
    await store.enqueue_inbox(tenant, "agent-a", "a's memory", None)
    await store.enqueue_inbox(tenant, "agent-b", "b's memory", None)
    claimed = await store.claim_inbox_batch(tenant, "agent-a", limit=10)
    assert [c["content"] for c in claimed] == ["a's memory"]
    assert await store.count_pending_inbox(tenant, "agent-b") == 1


async def test_namespace_id_round_trips(store, tenant):
    ns_id = str(uuid.uuid4())
    await store.enqueue_inbox(tenant, "default", "scoped", ns_id)
    [claimed] = await store.claim_inbox_batch(tenant, "default", limit=10)
    assert claimed["namespace_id"] == ns_id


# ---------------------------------------------------------------------------
# in-flight visibility (LIT-076)
# ---------------------------------------------------------------------------


async def test_inflight_counts_the_mid_write_window(store, tenant):
    """A write, immediately polled, reads non-zero until it is durably
    persisted — including the claimed-but-processing window where
    count_pending_inbox already reports 0 (the /viz/pending bug)."""
    await store.enqueue_inbox(tenant, "default", "landing soon", None)
    assert await store.count_pending_inbox(tenant, "default") == 1
    assert await store.count_inflight_inbox(tenant, "default") == 1

    [claimed] = await store.claim_inbox_batch(tenant, "default", limit=1)
    # The mid-write window: claimed, not yet persisted.
    assert await store.count_pending_inbox(tenant, "default") == 0
    assert await store.count_inflight_inbox(tenant, "default") == 1

    await store.complete_inbox(
        claimed["id"], claim_generation=claimed["claim_generation"]
    )
    assert await store.count_inflight_inbox(tenant, "default") == 0


async def test_failed_rows_are_not_inflight(store, tenant):
    """'failed' is terminal: the row is retained for inspection but the
    write is no longer in flight — pollers must not wait on it forever."""
    await store.enqueue_inbox(tenant, "default", "will fail", None)
    [claimed] = await store.claim_inbox_batch(tenant, "default", limit=1)
    await store.fail_inbox(
        claimed["id"], "boom", claim_generation=claimed["claim_generation"]
    )
    assert await store.count_inflight_inbox(tenant, "default") == 0

    # Crash recovery resets stuck 'processing' rows to 'pending' — those
    # re-enter both counts.
    await store.enqueue_inbox(tenant, "default", "stuck", None)
    await store.claim_inbox_batch(tenant, "default", limit=1)
    assert await store.recover_stuck_inbox(tenant, "default", 0.0) == 1
    assert await store.count_pending_inbox(tenant, "default") == 1
    assert await store.count_inflight_inbox(tenant, "default") == 1


async def test_orphaned_processing_rows_age_out_of_inflight(store, tenant):
    """PR #132 review: a 'processing' row locked longer than the stuck
    timeout is a dead worker's orphan — recover_stuck_inbox's own definition
    — and recovery only runs on worker start. With the age bound the orphan
    stops counting as in flight, so it cannot park the dream sweep
    indefinitely; unbounded (write visibility) it still counts, because the
    write genuinely has not landed."""
    await store.enqueue_inbox(tenant, "default", "orphan", None)
    [orphan] = await store.claim_inbox_batch(tenant, "default", limit=1)
    # Backdate the claim beyond the bound: the worker that took it is dead.
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE memory_inbox SET locked_at = now() - interval '1 hour'"
                " WHERE id = :id"
            ),
            {"id": orphan["id"]},
        )

    assert await store.count_inflight_inbox(tenant, "default") == 1
    assert (
        await store.count_inflight_inbox(
            tenant, "default", max_processing_age_seconds=300.0
        )
        == 0
    )

    # A freshly claimed row and a pending row still count under the bound.
    await store.enqueue_inbox(tenant, "default", "fresh claim", None)
    await store.claim_inbox_batch(tenant, "default", limit=1)
    await store.enqueue_inbox(tenant, "default", "still queued", None)
    assert (
        await store.count_inflight_inbox(
            tenant, "default", max_processing_age_seconds=300.0
        )
        == 2
    )


async def test_inflight_scope_counts_are_granular(store, tenant):
    """PR #132 review (blast radius): the sweep's busy-check counts only
    rows destined for the scope about to be dreamed. An agent's private
    write must not read a namespace as busy, and a namespace-bound write
    must not read the writer's agent scope as busy — the two scopes never
    overlap in query results (schema invariant)."""
    ns = str(uuid.uuid4())
    await store.enqueue_inbox(tenant, "default", "private note", None)
    await store.enqueue_inbox(tenant, "other-agent", "shared note", ns)

    # Agent form: only the agent's namespace-less rows.
    count = store.count_inflight_inbox_for_scope
    assert await count(tenant, agent_id="default") == 1
    assert await count(tenant, agent_id="other-agent") == 0
    # Namespace form: that namespace's rows, regardless of writing agent.
    assert await count(tenant, namespace_id=ns) == 1
    assert await count(tenant, namespace_id=str(uuid.uuid4())) == 0
    # Write visibility stays agent-wide: other-agent's write is in flight.
    assert await store.count_inflight_inbox(tenant, "other-agent") == 1

    # The age bound applies to scope counts identically.
    [claimed] = await store.claim_inbox_batch(tenant, "default", limit=1)
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE memory_inbox SET locked_at = now() - interval '1 hour'"
                " WHERE id = :id"
            ),
            {"id": claimed["id"]},
        )
    assert await count(tenant, agent_id="default") == 1
    assert (
        await count(tenant, agent_id="default", max_processing_age_seconds=300.0) == 0
    )

    # Exactly one of agent_id / namespace_id — the Dreamer scope rule.
    with pytest.raises(ValueError):
        await count(tenant)
    with pytest.raises(ValueError):
        await count(tenant, agent_id="default", namespace_id=ns)
