"""Durable write queue (PostgresMemoryStore mixin) — ADR-008.

Implements the ``InboxStorage`` protocol: enqueue a raw memory cheaply (before
ack), claim pending rows FIFO for the background worker, complete (delete) on
success, fail (retain) on exhaustion, and recover rows orphaned by a crashed
worker. The claim uses ``FOR UPDATE SKIP LOCKED`` so concurrent workers never
take the same row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, func, insert, or_, select, text, update

from .schema import memory_inbox

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


class PostgresInboxOps:
    """Mixin: durable memory_inbox queue. Expects ``self._engine``."""

    _engine: "AsyncEngine"

    async def enqueue_inbox(
        self,
        tenant_id: str,
        agent_id: str,
        content: str,
        namespace_id: str | None,
        reference_frame: dict | None = None,
        *,
        kind: str = "memory",
        depth: int = 0,
        session_id: str | None = None,
        source: str | None = None,
        provenance: dict | None = None,
        topic_id: int | None = None,
        api_key_id: int | None = None,
    ) -> int:
        """Commit a raw work-item row (status='pending') and return its id.

        Cheap — no LLM, no embedding. This is the durable ack point. A
        caller-supplied ``reference_frame`` is stored so the worker uses it
        verbatim instead of regenerating (preserves it across a crash).

        ``kind='document'`` (ADR-009) marks a node the worker decomposes by
        self-enqueuing; for those rows ``reference_frame`` carries the parent
        node's gist RF as context and ``depth`` is the recursion level.

        ``session_id``/``source`` (LIT-039) ride along to the worker so the
        add_events audit row carries the client session and originating tool.

        ``provenance`` (ADR-017) is the caller's epistemic-provenance payload;
        for document rows it is document-level and inherited by every
        self-enqueued child."""
        async with self._engine.begin() as conn:
            return (
                await conn.execute(
                    insert(memory_inbox)
                    .values(
                        tenant_id=tenant_id,
                        agent_id=agent_id,
                        content=content,
                        reference_frame=reference_frame,
                        namespace_id=namespace_id,
                        kind=kind,
                        depth=depth,
                        session_id=session_id,
                        source=source,
                        provenance=provenance,
                        topic_id=topic_id,
                        api_key_id=api_key_id,
                    )
                    .returning(memory_inbox.c.id)
                )
            ).scalar_one()

    async def claim_inbox_batch(
        self, tenant_id: str, agent_id: str, limit: int
    ) -> list[dict]:
        """Atomically claim up to ``limit`` pending rows in FIFO (id) order.

        Marks them 'processing' with locked_at=now(). The existing attempts
        counter is a monotonic claim generation, incremented on every claim
        (not on failure) and never reset by recovery. Return it as
        claim_generation; callers must retain it for terminal writes.
        SKIP LOCKED prevents simultaneous claims, not work continuing after
        stale recovery; generation-fenced terminal writes handle that race.
        """
        stmt = text(
            """
            UPDATE memory_inbox SET status = 'processing', locked_at = now(),
                                    attempts = attempts + 1
            WHERE id IN (
                SELECT id FROM memory_inbox
                WHERE tenant_id = :tenant_id
                  AND agent_id = :agent_id
                  AND status = 'pending'
                ORDER BY id
                LIMIT :limit
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id, content, reference_frame, namespace_id, kind, depth,
                      session_id, source, provenance, attempts, topic_id,
                      api_key_id
            """
        )
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    stmt,
                    {"tenant_id": tenant_id, "agent_id": agent_id, "limit": limit},
                )
            ).fetchall()
        # RETURNING does not preserve the subquery's ORDER BY, but the worker
        # must persist in FIFO (id) order — sort here.
        return [
            {
                "id": r[0],
                "content": r[1],
                "reference_frame": r[2],
                "namespace_id": str(r[3]) if r[3] is not None else None,
                "kind": r[4],
                "depth": r[5],
                "session_id": r[6],
                "source": r[7],
                "provenance": r[8],
                "claim_generation": r[9],
                "topic_id": r[10],
                "api_key_id": r[11],
            }
            for r in sorted(rows, key=lambda r: r[0])
        ]

    async def complete_inbox(
        self, inbox_id: int, *, claim_generation: int | None = None
    ) -> bool:
        """Delete only the caller's processing claim. False means ownership lost.

        Missing generations are rejected, never treated as an unfenced legacy
        write. Storage/commit failures raise rather than report ownership loss.
        """
        if type(claim_generation) is not int or claim_generation < 1:
            raise ValueError("claim_generation must be a positive integer")
        async with self._engine.begin() as conn:
            result = await conn.execute(
                delete(memory_inbox).where(
                    memory_inbox.c.id == inbox_id,
                    memory_inbox.c.status == "processing",
                    memory_inbox.c.attempts == claim_generation,
                )
            )
        return result.rowcount == 1

    async def fail_inbox(
        self, inbox_id: int, error: str, *, claim_generation: int | None = None
    ) -> bool:
        """Fail only the caller's processing claim; False means ownership lost."""
        if type(claim_generation) is not int or claim_generation < 1:
            raise ValueError("claim_generation must be a positive integer")
        async with self._engine.begin() as conn:
            result = await conn.execute(
                update(memory_inbox)
                .where(
                    memory_inbox.c.id == inbox_id,
                    memory_inbox.c.status == "processing",
                    memory_inbox.c.attempts == claim_generation,
                )
                .values(
                    status="failed",
                    error=error,
                )
            )
        return result.rowcount == 1

    async def recover_stuck_inbox(
        self, tenant_id: str, agent_id: str, older_than_seconds: float
    ) -> int:
        """Reset 'processing' rows locked longer than the threshold back to
        'pending' (a worker died mid-flight). Returns the count reset."""
        stmt = text(
            """
            UPDATE memory_inbox SET status = 'pending', locked_at = NULL
            WHERE tenant_id = :tenant_id
              AND agent_id = :agent_id
              AND status = 'processing'
              AND locked_at < now() - (:secs * interval '1 second')
            """
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(
                stmt,
                {
                    "tenant_id": tenant_id,
                    "agent_id": agent_id,
                    "secs": older_than_seconds,
                },
            )
        return result.rowcount

    async def count_pending_inbox(self, tenant_id: str, agent_id: str) -> int:
        """Number of rows still awaiting a claim (status='pending')."""
        async with self._engine.connect() as conn:
            return (
                await conn.execute(
                    select(func.count())
                    .select_from(memory_inbox)
                    .where(
                        memory_inbox.c.tenant_id == tenant_id,
                        memory_inbox.c.agent_id == agent_id,
                        memory_inbox.c.status == "pending",
                    )
                )
            ).scalar_one()

    async def count_inflight_inbox(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        max_processing_age_seconds: float | None = None,
    ) -> int:
        """Number of rows not yet durably persisted (status 'pending' or
        'processing') — a claimed row is still in flight until the worker
        completes it (LIT-076). 'failed' rows are terminal, not in flight.

        With ``max_processing_age_seconds`` set, 'processing' rows locked
        longer than that are excluded: ``recover_stuck_inbox`` already calls
        such a row a dead worker's orphan, and recovery only runs when a new
        worker starts — so an unbounded count would let a crashed write park
        the dream sweep indefinitely (PR #132 review). 'pending' rows always
        count."""
        async with self._engine.connect() as conn:
            return (
                await conn.execute(
                    select(func.count())
                    .select_from(memory_inbox)
                    .where(
                        memory_inbox.c.tenant_id == tenant_id,
                        memory_inbox.c.agent_id == agent_id,
                        _inflight_filter(max_processing_age_seconds),
                    )
                )
            ).scalar_one()

    async def count_inflight_inbox_for_scope(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        max_processing_age_seconds: float | None = None,
    ) -> int:
        """In-flight rows destined for ONE memory scope (the Dreamer scope
        rule: exactly one of ``agent_id`` / ``namespace_id`` is set).

        The sweep's busy-check (PR #132 review). ``count_inflight_inbox``
        answers "does agent A have any write in flight?" — right for write
        visibility, too coarse for scope gating: inbox rows carry their
        destination ``namespace_id``, and the two scopes never overlap in
        query results (schema invariant), so a namespace-bound write cannot
        affect an agent-scoped dream and vice versa.

        - agent form: rows with ``agent_id = A AND namespace_id IS NULL``
        - namespace form: rows with ``namespace_id = N`` (any agent)

        Same ``max_processing_age_seconds`` bound as
        ``count_inflight_inbox``."""
        if (agent_id is None) == (namespace_id is None):
            raise ValueError("exactly one of agent_id / namespace_id must be set")
        if agent_id is not None:
            scope = and_(
                memory_inbox.c.agent_id == agent_id,
                memory_inbox.c.namespace_id.is_(None),
            )
        else:
            scope = memory_inbox.c.namespace_id == namespace_id
        async with self._engine.connect() as conn:
            return (
                await conn.execute(
                    select(func.count())
                    .select_from(memory_inbox)
                    .where(
                        memory_inbox.c.tenant_id == tenant_id,
                        scope,
                        _inflight_filter(max_processing_age_seconds),
                    )
                )
            ).scalar_one()


def _inflight_filter(max_processing_age_seconds: float | None):
    """SQL condition for "this row is in flight" (LIT-076): 'pending' or
    'processing', with 'processing' optionally bounded to rows locked within
    the stuck timeout — older ones are dead-worker orphans by
    ``recover_stuck_inbox``'s definition (PR #132 review)."""
    if max_processing_age_seconds is None:
        return memory_inbox.c.status.in_(("pending", "processing"))
    return or_(
        memory_inbox.c.status == "pending",
        and_(
            memory_inbox.c.status == "processing",
            memory_inbox.c.locked_at
            >= text("now() - (:fresh_secs * interval '1 second')").bindparams(
                fresh_secs=max_processing_age_seconds
            ),
        ),
    )
