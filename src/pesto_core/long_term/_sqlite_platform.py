"""API keys, usage logs, and query logs (SqliteMemoryStore mixin)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from loguru import logger

from ._sqlite_util import dump_json, iso, load_json, utc_now
from .sqlite_schema import SQLITE_SCHEMA_REVISION


class SqlitePlatformOps:
    """Mixin: API keys, usage metering, query observability."""

    async def get_service_status(self, tenant_id: str) -> dict:
        async def _run(conn):
            row = await (
                await conn.execute(
                    "SELECT version FROM schema_migrations "
                    "ORDER BY applied_at DESC LIMIT 1"
                )
            ).fetchone()
            pending = await (
                await conn.execute(
                    """
                    SELECT COUNT(*) FROM memory_inbox
                    WHERE tenant_id = ? AND status = 'pending'
                    """,
                    (tenant_id,),
                )
            ).fetchone()
            revision = row["version"] if row is not None else SQLITE_SCHEMA_REVISION
            return {
                "db": True,
                "migration_revision": revision,
                "inbox_pending": int(pending[0]),
            }

        return await self._read(_run)

    async def lookup_api_key(
        self, key_hash: str
    ) -> tuple[str, int, int | None, str | None] | None:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT tenant_id, id, requests_per_minute, agent_id
                    FROM api_keys
                    WHERE key_hash = ? AND revoked_at IS NULL
                    """,
                    (key_hash,),
                )
            ).fetchone()

        row = await self._read(_run)
        if row is None:
            return None
        agent_id = row["agent_id"] or None
        return (row["tenant_id"], row["id"], row["requests_per_minute"], agent_id)

    async def create_api_key(
        self,
        tenant_id: str,
        key_hash: str,
        label: str,
        *,
        agent_id: str | None = None,
    ) -> int:
        if agent_id is not None:
            agent_id = agent_id.strip() or None
        if agent_id is not None and len(agent_id) > 255:
            raise ValueError("agent_id must be at most 255 characters")

        async def _run(conn):
            now = utc_now()
            await conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, created_at) VALUES (?, ?)",
                (tenant_id, now),
            )
            cur = await conn.execute(
                """
                INSERT INTO api_keys (
                    key_hash, tenant_id, label, agent_id, created_at
                ) VALUES (?, ?, ?, ?, ?)
                RETURNING id
                """,
                (key_hash, tenant_id, label, agent_id, now),
            )
            row = await cur.fetchone()
            return int(row[0])

        return await self._write(_run)

    async def create_api_key_replacing_label(
        self,
        tenant_id: str,
        key_hash: str,
        label: str,
        *,
        agent_id: str | None = None,
    ) -> int:
        if agent_id is not None:
            agent_id = agent_id.strip() or None
        if agent_id is not None and len(agent_id) > 255:
            raise ValueError("agent_id must be at most 255 characters")

        async def _run(conn):
            now = utc_now()
            await conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, created_at) VALUES (?, ?)",
                (tenant_id, now),
            )
            await conn.execute(
                """
                UPDATE api_keys SET revoked_at = ?
                WHERE tenant_id = ? AND label = ? AND revoked_at IS NULL
                """,
                (now, tenant_id, label),
            )
            cur = await conn.execute(
                """
                INSERT INTO api_keys (
                    key_hash, tenant_id, label, agent_id, created_at
                ) VALUES (?, ?, ?, ?, ?)
                RETURNING id
                """,
                (key_hash, tenant_id, label, agent_id, now),
            )
            row = await cur.fetchone()
            return int(row[0])

        return await self._write(_run)

    async def revoke_api_key(self, key_id: int) -> bool:
        async def _run(conn):
            cur = await conn.execute(
                """
                UPDATE api_keys SET revoked_at = ?
                WHERE id = ? AND revoked_at IS NULL
                """,
                (utc_now(), key_id),
            )
            return cur.rowcount > 0

        return await self._write(_run)

    async def list_api_keys(self, tenant_id: str) -> list[dict]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT id, label, agent_id, created_at, revoked_at
                    FROM api_keys WHERE tenant_id = ?
                    ORDER BY id DESC
                    """,
                    (tenant_id,),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [
            {
                "id": r["id"],
                "label": r["label"],
                "agent_id": r["agent_id"],
                "created_at": iso(r["created_at"]),
                "revoked_at": iso(r["revoked_at"]),
            }
            for r in rows
        ]

    async def revoke_tenant_api_key(
        self, tenant_id: str, key_id: int, *, agent_id: str | None = None
    ) -> bool:
        async def _run(conn):
            sql = """
                UPDATE api_keys SET revoked_at = ?
                WHERE id = ? AND tenant_id = ? AND revoked_at IS NULL
            """
            params: list = [utc_now(), key_id, tenant_id]
            if agent_id is not None:
                sql += " AND agent_id = ?"
                params.append(agent_id)
            cur = await conn.execute(sql, params)
            return cur.rowcount > 0

        return await self._write(_run)

    async def list_key_agent_ids(self, tenant_id: str) -> list[str]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT DISTINCT agent_id FROM api_keys
                    WHERE tenant_id = ? AND agent_id IS NOT NULL
                      AND revoked_at IS NULL
                    """,
                    (tenant_id,),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [row["agent_id"] for row in rows if row["agent_id"]]

    async def revoke_agent_keys(self, tenant_id: str, agent_id: str) -> int:
        async def _run(conn):
            cur = await conn.execute(
                """
                UPDATE api_keys SET revoked_at = ?
                WHERE tenant_id = ? AND agent_id = ? AND revoked_at IS NULL
                """,
                (utc_now(), tenant_id, agent_id),
            )
            return cur.rowcount

        return await self._write(_run)

    async def count_recent_requests(
        self, api_key_id: int, window_seconds: int = 60
    ) -> int:
        cutoff = (datetime.now(UTC) - timedelta(seconds=window_seconds)).isoformat()

        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    SELECT COUNT(*) FROM usage_logs
                    WHERE api_key_id = ? AND timestamp > ?
                    """,
                    (api_key_id, cutoff),
                )
            ).fetchone()
            return int(row[0] or 0)

        return await self._read(_run)

    async def log_usage(
        self, tenant_id: str, tool: str, api_key_id: int | None
    ) -> None:
        try:

            async def _run(conn):
                await conn.execute(
                    """
                    INSERT INTO usage_logs (tenant_id, tool, api_key_id, timestamp)
                    VALUES (?, ?, ?, ?)
                    """,
                    (tenant_id, tool, api_key_id, utc_now()),
                )

            await self._write(_run)
        except Exception:
            logger.warning("Failed to log usage for tenant={} tool={}", tenant_id, tool)

    async def log_query(
        self,
        tenant_id: str,
        *,
        agent_id: str,
        namespace_id: str | None,
        query_text: str,
        query_rf: dict | None,
        results: list[tuple[int, float]],
        top_k: int,
        session_id: str | None = None,
    ) -> None:
        try:

            async def _run(conn):
                cur = await conn.execute(
                    """
                    INSERT INTO query_logs (
                        tenant_id, agent_id, namespace_id, query_text, query_rf,
                        top_k, result_count, session_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        tenant_id,
                        agent_id,
                        namespace_id,
                        query_text,
                        dump_json(query_rf),
                        top_k,
                        len(results),
                        session_id,
                        utc_now(),
                    ),
                )
                row = await cur.fetchone()
                query_id = row[0]
                for rank, (action_id, score) in enumerate(results):
                    await conn.execute(
                        """
                        INSERT INTO retrieval_results (
                            query_log_id, action_id, rank, final_score
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (query_id, action_id, rank, score),
                    )

            await self._write(_run)
        except Exception:
            logger.warning("Failed to log query for tenant={}", tenant_id)

    async def log_add_event(
        self,
        tenant_id: str,
        *,
        agent_id: str | None,
        namespace_id: str | None,
        action_id: int | None,
        session_id: str | None,
        source: str | None,
        rf: dict | None,
        salience: float | None,
        links_created: int | None,
        linked_action_ids: list[int] | None,
        duration_ms: int | None,
        fragment: bool | None = None,
        provenance: dict | None = None,
        api_key_id: int | None = None,
    ) -> None:
        try:
            from ._sqlite_receipts import _write_event

            async def _run(conn):
                fragment_val = None if fragment is None else int(fragment)
                await conn.execute(
                    """
                    INSERT INTO add_events (
                        tenant_id, agent_id, namespace_id, action_id, session_id,
                        source, rf, salience, links_created, linked_action_ids,
                        fragment, duration_ms, provenance, api_key_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        agent_id,
                        namespace_id,
                        action_id,
                        session_id,
                        source,
                        dump_json(rf),
                        salience,
                        links_created,
                        dump_json(linked_action_ids),
                        fragment_val,
                        duration_ms,
                        dump_json(provenance),
                        api_key_id,
                        utc_now(),
                    ),
                )
                if action_id is not None:
                    await _write_event(
                        conn,
                        tenant_id,
                        action_id,
                        "add",
                        actor_agent=agent_id,
                        actor_key_id=api_key_id,
                        session_id=session_id,
                        source=source,
                        text_snapshot=None,
                    )

            await self._write(_run)
        except Exception:
            logger.warning("Failed to log add event for tenant={}", tenant_id)

    async def list_add_events(
        self,
        tenant_id: str,
        *,
        since_id: int = 0,
        limit: int = 100,
        descending: bool = False,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[dict]:
        sql = "SELECT * FROM add_events WHERE tenant_id = ?"
        params: list = [tenant_id]
        if since_id:
            sql += " AND id > ?"
            params.append(since_id)
        if namespace_id is not None:
            sql += " AND namespace_id = ?"
            params.append(namespace_id)
        elif agent_id is not None:
            sql += " AND agent_id = ? AND namespace_id IS NULL"
            params.append(agent_id)
        sql += " ORDER BY id DESC" if descending else " ORDER BY id ASC"
        sql += " LIMIT ?"
        params.append(limit)

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        rows = await self._read(_run)
        return [
            {
                "id": r["id"],
                "action_id": r["action_id"],
                "agent_id": r["agent_id"],
                "namespace_id": str(r["namespace_id"]) if r["namespace_id"] else None,
                "source": r["source"],
                "session_id": r["session_id"],
                "rf": load_json(r["rf"]),
                "salience": r["salience"],
                "links_created": r["links_created"],
                "linked_action_ids": load_json(r["linked_action_ids"]),
                "fragment": None if r["fragment"] is None else bool(r["fragment"]),
                "duration_ms": r["duration_ms"],
                "created_at": iso(r["created_at"]),
            }
            for r in rows
        ]

    async def get_memory_trace(
        self, tenant_id: str, action_id: int, *, agent_id: str | None = None
    ) -> dict | None:
        if agent_id is not None:

            async def _owned(conn):
                return await (
                    await conn.execute(
                        """
                        SELECT id FROM actions
                        WHERE tenant_id = ? AND id = ? AND agent_id = ?
                        """,
                        (tenant_id, action_id, agent_id),
                    )
                ).fetchone()

            if await self._read(_owned) is None:
                return None
        subgraphs = await self.get_action_subgraphs(tenant_id, [action_id])
        if not subgraphs:
            return None
        sg = subgraphs[0]

        async def _run(conn):
            meta_row = await (
                await conn.execute(
                    """
                    SELECT created_at, retrieval_count, salience, last_retrieved_at
                    FROM actions WHERE tenant_id = ? AND id = ?
                    """,
                    (tenant_id, action_id),
                )
            ).fetchone()
            retrieval_rows = await (
                await conn.execute(
                    """
                    SELECT q.id, q.agent_id, q.namespace_id, q.query_text, q.query_rf,
                           q.created_at, r.rank, r.final_score
                    FROM retrieval_results r
                    JOIN query_logs q ON q.id = r.query_log_id
                    WHERE r.action_id = ? AND q.tenant_id = ?
                    ORDER BY q.created_at DESC, q.id DESC
                    """,
                    (action_id, tenant_id),
                )
            ).fetchall()
            link_rows = await (
                await conn.execute(
                    """
                    SELECT action_id_1, action_id_2 FROM action_links
                    WHERE action_id_1 = ? OR action_id_2 = ?
                    """,
                    (action_id, action_id),
                )
            ).fetchall()
            linked_ids = {(id2 if id1 == action_id else id1) for id1, id2 in link_rows}
            linked_memories: list[dict] = []
            if linked_ids:
                placeholders = ",".join("?" for _ in linked_ids)
                linked_rows = await (
                    await conn.execute(
                        f"""
                        SELECT id, action_text FROM actions
                        WHERE tenant_id = ? AND id IN ({placeholders})
                        """,
                        (tenant_id, *linked_ids),
                    )
                ).fetchall()
                linked_memories = [
                    {"id": r["id"], "text": r["action_text"]} for r in linked_rows
                ]
            replaced_rows = await (
                await conn.execute(
                    """
                    SELECT a.id, a.action_text
                    FROM memory_relations r
                    JOIN actions a ON a.id = r.to_action_id
                    WHERE r.tenant_id = ? AND r.from_action_id = ?
                      AND r.relation_type = 'supersedes' AND a.tenant_id = ?
                    ORDER BY a.id ASC
                    """,
                    (tenant_id, action_id, tenant_id),
                )
            ).fetchall()
            replaces = [
                {"id": row["id"], "text": row["action_text"]} for row in replaced_rows
            ]
            return meta_row, retrieval_rows, linked_memories, replaces

        meta_row, retrieval_rows, linked_memories, replaces = await self._read(_run)
        return {
            "id": action_id,
            "text": sg["action_text"],
            "agent_id": sg["agent_id"],
            "namespace_id": (str(sg["namespace_id"]) if sg["namespace_id"] else None),
            "field": sg["field"],
            "reference_frame": {
                "goals": sg["goals"],
                "entities": sg["entities"],
                "emotional_valence": sg["emotional_valence"],
                "temporal_scope": sg["temporal_scope"],
                "constraints": sg["constraints"],
                "field": sg["field"],
            },
            "created_at": iso(meta_row["created_at"]) if meta_row else None,
            "retrieval_count": int(meta_row["retrieval_count"]) if meta_row else 0,
            "salience": float(meta_row["salience"]) if meta_row else None,
            "last_retrieved_at": (
                iso(meta_row["last_retrieved_at"]) if meta_row else None
            ),
            "retrievals": [
                {
                    "query_log_id": r["id"],
                    "agent_id": r["agent_id"],
                    "namespace_id": str(r["namespace_id"])
                    if r["namespace_id"]
                    else None,
                    "query_text": r["query_text"],
                    "query_rf": load_json(r["query_rf"]),
                    "created_at": iso(r["created_at"]),
                    "rank": r["rank"],
                    "final_score": r["final_score"],
                }
                for r in retrieval_rows
            ],
            "linked_memories": linked_memories,
            "replaces": replaces,
        }

    async def list_queries(
        self, tenant_id: str, *, limit: int = 50, agent_id: str | None = None
    ) -> list[dict]:
        sql = """
            SELECT id, agent_id, namespace_id, query_text, top_k,
                   result_count, created_at
            FROM query_logs WHERE tenant_id = ?
        """
        params: list = [tenant_id]
        if agent_id is not None:
            sql += " AND agent_id = ?"
            params.append(agent_id)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        rows = await self._read(_run)
        return [
            {
                "id": r["id"],
                "agent_id": r["agent_id"],
                "namespace_id": str(r["namespace_id"]) if r["namespace_id"] else None,
                "query_text": r["query_text"],
                "top_k": r["top_k"],
                "result_count": r["result_count"],
                "created_at": iso(r["created_at"]),
            }
            for r in rows
        ]
