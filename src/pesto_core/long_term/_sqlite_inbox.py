"""Durable write queue (SqliteMemoryStore mixin).

The claim is a single-writer ``BEGIN IMMEDIATE`` transaction plus
``UPDATE ... RETURNING``, so concurrent claimers never take the same row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ._sqlite_util import dump_json, load_json, utc_now


class SqliteInboxOps:
    """Mixin: durable memory_inbox queue."""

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
        async def _run(conn):
            cur = await conn.execute(
                """
                INSERT INTO memory_inbox (
                    tenant_id, agent_id, content, reference_frame, namespace_id,
                    kind, depth, session_id, source, provenance, topic_id,
                    api_key_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    tenant_id,
                    agent_id,
                    content,
                    dump_json(reference_frame),
                    namespace_id,
                    kind,
                    depth,
                    session_id,
                    source,
                    dump_json(provenance),
                    topic_id,
                    api_key_id,
                    utc_now(),
                ),
            )
            row = await cur.fetchone()
            return int(row[0])

        return await self._write(_run)

    async def claim_inbox_batch(
        self, tenant_id: str, agent_id: str, limit: int
    ) -> list[dict]:
        async def _run(conn):
            rows = await (
                await conn.execute(
                    """
                    UPDATE memory_inbox
                    SET status = 'processing',
                        locked_at = ?,
                        attempts = attempts + 1
                    WHERE id IN (
                        SELECT id FROM (
                            SELECT id FROM memory_inbox
                            WHERE tenant_id = ?
                              AND agent_id = ?
                              AND status = 'pending'
                            ORDER BY id
                            LIMIT ?
                        )
                    )
                    RETURNING id, content, reference_frame, namespace_id, kind,
                              depth, session_id, source, provenance, attempts,
                              topic_id, api_key_id
                    """,
                    (utc_now(), tenant_id, agent_id, limit),
                )
            ).fetchall()
            return rows

        rows = await self._write(_run)
        return [
            {
                "id": r["id"],
                "content": r["content"],
                "reference_frame": load_json(r["reference_frame"]),
                "namespace_id": (
                    str(r["namespace_id"]) if r["namespace_id"] is not None else None
                ),
                "kind": r["kind"],
                "depth": r["depth"],
                "session_id": r["session_id"],
                "source": r["source"],
                "provenance": load_json(r["provenance"]),
                "claim_generation": r["attempts"],
                "topic_id": r["topic_id"],
                "api_key_id": r["api_key_id"],
            }
            for r in sorted(rows, key=lambda r: r["id"])
        ]

    async def complete_inbox(
        self, inbox_id: int, *, claim_generation: int | None = None
    ) -> bool:
        if type(claim_generation) is not int or claim_generation < 1:
            raise ValueError("claim_generation must be a positive integer")

        async def _run(conn):
            cur = await conn.execute(
                """
                DELETE FROM memory_inbox
                WHERE id = ? AND status = 'processing' AND attempts = ?
                """,
                (inbox_id, claim_generation),
            )
            return cur.rowcount == 1

        return await self._write(_run)

    async def fail_inbox(
        self, inbox_id: int, error: str, *, claim_generation: int | None = None
    ) -> bool:
        if type(claim_generation) is not int or claim_generation < 1:
            raise ValueError("claim_generation must be a positive integer")

        async def _run(conn):
            cur = await conn.execute(
                """
                UPDATE memory_inbox
                SET status = 'failed', error = ?
                WHERE id = ? AND status = 'processing' AND attempts = ?
                """,
                (error, inbox_id, claim_generation),
            )
            return cur.rowcount == 1

        return await self._write(_run)

    async def recover_stuck_inbox(
        self, tenant_id: str, agent_id: str, older_than_seconds: float
    ) -> int:
        cutoff = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).isoformat()

        async def _run(conn):
            cur = await conn.execute(
                """
                UPDATE memory_inbox
                SET status = 'pending', locked_at = NULL
                WHERE tenant_id = ?
                  AND agent_id = ?
                  AND status = 'processing'
                  AND locked_at < ?
                """,
                (tenant_id, agent_id, cutoff),
            )
            return cur.rowcount

        return await self._write(_run)

    async def count_pending_inbox(self, tenant_id: str, agent_id: str) -> int:
        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    SELECT COUNT(*) FROM memory_inbox
                    WHERE tenant_id = ? AND agent_id = ? AND status = 'pending'
                    """,
                    (tenant_id, agent_id),
                )
            ).fetchone()
            return int(row[0])

        return await self._read(_run)

    def _inflight_clause(
        self, max_processing_age_seconds: float | None
    ) -> tuple[str, list]:
        if max_processing_age_seconds is None:
            return "status IN ('pending', 'processing')", []
        cutoff = (
            datetime.now(UTC) - timedelta(seconds=max_processing_age_seconds)
        ).isoformat()
        return (
            "(status = 'pending' OR (status = 'processing' AND locked_at >= ?))",
            [cutoff],
        )

    async def count_inflight_inbox(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        max_processing_age_seconds: float | None = None,
    ) -> int:
        clause, extra = self._inflight_clause(max_processing_age_seconds)

        async def _run(conn):
            row = await (
                await conn.execute(
                    f"""
                    SELECT COUNT(*) FROM memory_inbox
                    WHERE tenant_id = ? AND agent_id = ? AND {clause}
                    """,
                    (tenant_id, agent_id, *extra),
                )
            ).fetchone()
            return int(row[0])

        return await self._read(_run)

    async def count_inflight_inbox_for_scope(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        max_processing_age_seconds: float | None = None,
    ) -> int:
        if (agent_id is None) == (namespace_id is None):
            raise ValueError("exactly one of agent_id / namespace_id must be set")
        clause, extra = self._inflight_clause(max_processing_age_seconds)
        if agent_id is not None:
            scope_sql = "agent_id = ? AND namespace_id IS NULL"
            scope_params: list = [agent_id]
        else:
            scope_sql = "namespace_id = ?"
            scope_params = [namespace_id]

        async def _run(conn):
            row = await (
                await conn.execute(
                    f"""
                    SELECT COUNT(*) FROM memory_inbox
                    WHERE tenant_id = ? AND {scope_sql} AND {clause}
                    """,
                    (tenant_id, *scope_params, *extra),
                )
            ).fetchone()
            return int(row[0])

        return await self._read(_run)
