"""Memory persistence and activation queries (SqliteMemoryStore mixin)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..reference_frame.schemas import DOMAINS, LINKING_DOMAINS
from ._sqlite_util import (
    dump_json,
    load_json,
    pack_embedding,
    parse_dt,
    placeholders,
    protected_sql,
    scope_sql,
    utc_now,
)
from .links import shares_any_tag
from .salience import resolve_confidence
from .schema import DOMAIN_TABLES, DREAM_AGENT_SENTINEL
from .stance import may_link

if TYPE_CHECKING:
    from ..memory_base.schemas import Memory
    from .store import ValueEmbeddingsByDomain


def _domain_table(domain: str) -> str:
    key = domain if domain.startswith("action_") else f"action_{domain}"
    if key not in DOMAIN_TABLES:
        raise ValueError(f"Unknown domain table: {domain!r}")
    return key


class SqliteMemoryOps:
    """Mixin: memory rows + activation."""

    async def add_memory(
        self,
        tenant_id: str,
        agent_id: str,
        memory: "Memory",
        value_embeddings_by_domain: "ValueEmbeddingsByDomain",
        *,
        salience: float = 0.5,
        namespace_id: str | None = None,
        text_embedding: list[float] | None = None,
        topic_id: int | None = None,
    ) -> dict:
        rf = memory.reference_frame
        if rf is None:
            raise ValueError(
                "memory.reference_frame is None; LTM add_memory expects a reference "
                "frame (the add pipeline always provides one)."
            )
        rf_dict: dict[str, Any] = rf.to_dict() if hasattr(rf, "to_dict") else rf
        field = (rf_dict.get("field") or "").strip() or None
        action_text = memory.action
        provenance = (
            memory.provenance.model_dump() if memory.provenance is not None else None
        )

        async def _run(conn):
            now = utc_now()
            await conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, created_at) VALUES (?, ?)",
                (tenant_id, now),
            )
            cur = await conn.execute(
                """
                INSERT INTO actions (
                    tenant_id, agent_id, action_text, field, salience,
                    namespace_id, text_embedding, provenance, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    tenant_id,
                    agent_id,
                    action_text,
                    field,
                    salience,
                    namespace_id,
                    pack_embedding(text_embedding),
                    dump_json(provenance),
                    now,
                ),
            )
            action_id = (await cur.fetchone())[0]
            for domain in DOMAINS:
                table = _domain_table(domain)
                for value_str, embedding in (
                    value_embeddings_by_domain.get(domain) or []
                ):
                    await conn.execute(
                        (
                            f"INSERT INTO {table} "
                            "(action_id, value, embedding) VALUES (?, ?, ?)"
                        ),
                        (action_id, value_str, pack_embedding(embedding)),
                    )

            new_tags: list[str] = []
            for domain in LINKING_DOMAINS:
                for value_str, _embedding in (
                    value_embeddings_by_domain.get(domain) or []
                ):
                    tag = str(value_str).strip()
                    if tag:
                        new_tags.append(tag)
            other_tags: dict[int, set[str]] = {}
            if new_tags:
                scope, scope_params = scope_sql(
                    "a", agent_id=agent_id, namespace_id=namespace_id
                )
                for domain in LINKING_DOMAINS:
                    table = _domain_table(domain)
                    rows = await (
                        await conn.execute(
                            f"""
                            SELECT d.action_id, d.value
                            FROM {table} d
                            JOIN actions a ON a.id = d.action_id
                            WHERE d.action_id != ?
                              AND a.tenant_id = ?
                              AND a.archived_at IS NULL
                              AND a.deleted_at IS NULL
                              {scope}
                            """,
                            (action_id, tenant_id, *scope_params),
                        )
                    ).fetchall()
                    for other_id, value in rows:
                        if value:
                            other_tags.setdefault(other_id, set()).add(value)
            other_meta: dict[int, tuple[str, dict | None]] = {}
            if other_tags:
                ids = list(other_tags)
                rows = await (
                    await conn.execute(
                        f"""
                        SELECT id, action_text, provenance FROM actions
                        WHERE id IN ({placeholders(len(ids))})
                        """,
                        ids,
                    )
                ).fetchall()
                other_meta = {
                    row["id"]: (
                        row["action_text"] or "",
                        load_json(row["provenance"])
                        if isinstance(load_json(row["provenance"]), dict)
                        else None,
                    )
                    for row in rows
                }
            linked_ids: set[int] = set()
            for other_id, tags in other_tags.items():
                if not shares_any_tag(new_tags, tags):
                    continue
                other_text, other_prov = other_meta.get(other_id, ("", None))
                if not may_link(action_text, other_text, provenance, other_prov):
                    continue
                linked_ids.add(other_id)
                aid1, aid2 = sorted((action_id, other_id))
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO action_links (action_id_1, action_id_2)
                    VALUES (?, ?)
                    """,
                    (aid1, aid2),
                )

            if topic_id is not None:
                topic_row = await (
                    await conn.execute(
                        "SELECT id, namespace_id FROM topics "
                        "WHERE id = ? AND tenant_id = ?",
                        (topic_id, tenant_id),
                    )
                ).fetchone()
                if topic_row is None:
                    raise ValueError(f"topic {topic_id} is not in tenant {tenant_id!r}")
                topic_namespace = (
                    str(topic_row["namespace_id"])
                    if topic_row["namespace_id"] is not None
                    else None
                )
                if topic_namespace != namespace_id:
                    raise ValueError(
                        "topic namespace does not match the memory namespace"
                    )
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO topic_memories (
                        topic_id, action_id, attached_by_agent, created_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (topic_id, action_id, agent_id, now),
                )
                await conn.execute(
                    """
                    UPDATE topics SET
                      rebuild_dirty = 1,
                      rebuild_state = CASE
                        WHEN rebuild_state = 'processing' THEN 'processing'
                        ELSE 'pending'
                      END,
                      updated_at = ?
                    WHERE id = ?
                    """,
                    (now, topic_id),
                )
            return action_id, linked_ids

        action_id, linked_ids = await self._write(_run)
        logger.debug(
            "Persisted memory action_id={} tenant_id={} namespace_id={}",
            action_id,
            tenant_id,
            namespace_id,
        )
        return {
            "action_id": action_id,
            "links_created": len(linked_ids),
            "linked_action_ids": sorted(linked_ids),
        }

    async def add_link(
        self, tenant_id: str, action_id_1: int, action_id_2: int
    ) -> bool:
        if action_id_1 == action_id_2:
            return False
        lo, hi = sorted((action_id_1, action_id_2))

        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    SELECT COUNT(*) FROM actions
                    WHERE tenant_id = ? AND id IN (?, ?)
                    """,
                    (tenant_id, lo, hi),
                )
            ).fetchone()
            if int(row[0]) != 2:
                return False
            cur = await conn.execute(
                """
                INSERT OR IGNORE INTO action_links (action_id_1, action_id_2)
                VALUES (?, ?)
                """,
                (lo, hi),
            )
            return (cur.rowcount or 0) > 0

        return await self._write(_run)

    async def find_memories_by_source_prefix(
        self,
        tenant_id: str,
        namespace_id: str,
        source_prefix: str,
    ) -> list[dict]:
        if source_prefix == "":
            return []

        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT id, action_text, provenance, archived_at, pinned_at
                    FROM actions
                    WHERE tenant_id = ?
                      AND namespace_id = ?
                      AND json_type(provenance) = 'object'
                      AND substr(json_extract(provenance, '$.source_id'), 1, ?) = ?
                    ORDER BY id ASC
                    """,
                    (tenant_id, namespace_id, len(source_prefix), source_prefix),
                )
            ).fetchall()

        rows = await self._read(_run)
        found = []
        for row in rows:
            provenance = load_json(row["provenance"]) or {}
            found.append(
                {
                    "action_id": row["id"],
                    "text": row["action_text"],
                    "provenance": provenance,
                    "archived": row["archived_at"] is not None,
                    "pinned": row["pinned_at"] is not None,
                    "source_id": provenance.get("source_id"),
                }
            )
        return found

    async def delete_memory(
        self,
        tenant_id: str,
        action_id: int,
        *,
        agent_id: str | None = None,
        reason: str | None = None,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
    ) -> bool:
        from ._sqlite_receipts import _write_event
        from .receipts import DEFAULT_DELETE_REASON, clean_reason

        reason = clean_reason(reason, default=DEFAULT_DELETE_REASON)

        async def _run(conn):
            sql = f"""
                SELECT id FROM actions
                WHERE tenant_id = ? AND id = ? AND deleted_at IS NULL
                  AND {protected_sql("actions")}
            """
            params: list[Any] = [tenant_id, action_id, tenant_id]
            if agent_id is not None:
                sql += " AND agent_id = ?"
                params.append(agent_id)
            if await (await conn.execute(sql, params)).fetchone() is not None:
                return False
            version = await (
                await conn.execute(
                    "SELECT id FROM topic_gist_versions WHERE gist_action_id = ?",
                    (action_id,),
                )
            ).fetchone()
            if version is not None:
                return False
            update_sql = """
                UPDATE actions SET deleted_at = ?
                WHERE tenant_id = ? AND id = ? AND deleted_at IS NULL
            """
            update_params: list[Any] = [utc_now(), tenant_id, action_id]
            if agent_id is not None:
                update_sql += " AND agent_id = ?"
                update_params.append(agent_id)
            update_sql += " RETURNING id"
            deleted = await (await conn.execute(update_sql, update_params)).fetchone()
            if deleted is None:
                return False
            await _write_event(
                conn,
                tenant_id,
                action_id,
                "delete",
                actor_agent=actor_agent or agent_id,
                actor_key_id=actor_key_id,
                reason=reason,
            )
            return True

        try:
            return await self._write(_run)
        except Exception:
            return False

    async def delete_memory_if_underived(self, tenant_id: str, action_id: int) -> bool:
        from ._sqlite_receipts import scrub_memory_text

        async def _run(conn):
            row = await (
                await conn.execute(
                    f"""
                    SELECT id FROM actions
                    WHERE id = ? AND tenant_id = ?
                      AND NOT {protected_sql("actions")}
                      AND NOT EXISTS (
                        SELECT 1 FROM memory_derivations WHERE derived_id = ?
                      )
                    """,
                    (action_id, tenant_id, tenant_id, action_id),
                )
            ).fetchone()
            if row is None:
                return False
            await scrub_memory_text(conn, tenant_id, [action_id])
            cur = await conn.execute(
                f"""
                DELETE FROM actions
                WHERE id = ? AND tenant_id = ?
                  AND NOT {protected_sql("actions")}
                  AND NOT EXISTS (
                    SELECT 1 FROM memory_derivations WHERE derived_id = ?
                  )
                """,
                (action_id, tenant_id, tenant_id, action_id),
            )
            return (cur.rowcount or 0) > 0

        try:
            return await self._write(_run)
        except Exception:
            return False

    async def _wipe_actions(
        self, conn, tenant_id: str, targeted_sql: str, params: list
    ):
        from ._sqlite_receipts import scrub_memory_text

        ids = [
            row[0]
            for row in await (await conn.execute(targeted_sql, params)).fetchall()
        ]
        if ids:
            ph = placeholders(len(ids))
            await conn.execute(
                f"""
                UPDATE topics SET current_gist_id = NULL
                WHERE tenant_id = ? AND current_gist_id IN ({ph})
                """,
                (tenant_id, *ids),
            )
            await conn.execute(
                f"DELETE FROM topic_gist_versions WHERE gist_action_id IN ({ph})",
                ids,
            )
            await scrub_memory_text(conn, tenant_id, ids)
        return ids

    async def delete_all_memories(
        self, tenant_id: str, *, agent_id: str | None = None
    ) -> int:
        targeted = "SELECT id FROM actions WHERE tenant_id = ?"
        params: list[Any] = [tenant_id]
        delete_sql = "DELETE FROM actions WHERE tenant_id = ?"
        delete_params: list[Any] = [tenant_id]
        if agent_id is not None:
            targeted += " AND agent_id = ?"
            params.append(agent_id)
            delete_sql += " AND agent_id = ?"
            delete_params.append(agent_id)

        async def _run(conn):
            await self._wipe_actions(conn, tenant_id, targeted, params)
            cur = await conn.execute(delete_sql, delete_params)
            return cur.rowcount

        return await self._write(_run)

    async def delete_private_memories(self, tenant_id: str, agent_id: str) -> int:
        targeted = """
            SELECT id FROM actions
            WHERE tenant_id = ? AND agent_id = ? AND namespace_id IS NULL
        """
        params = [tenant_id, agent_id]

        async def _run(conn):
            await self._wipe_actions(conn, tenant_id, targeted, params)
            cur = await conn.execute(
                """
                DELETE FROM actions
                WHERE tenant_id = ? AND agent_id = ? AND namespace_id IS NULL
                """,
                (tenant_id, agent_id),
            )
            return cur.rowcount

        return await self._write(_run)

    async def activate_by_domain(
        self,
        tenant_id: str,
        domain: str,
        query_embedding: list[float],
        top_k: int = 50,
        *,
        agent_id: str | None = None,
        candidate_action_ids: list[int] | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, float]]:
        if domain not in DOMAINS:
            raise ValueError(f"domain must be one of {DOMAINS}, got {domain!r}")
        table = _domain_table(domain)
        scope, scope_params = scope_sql(
            "a", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT a.id, MAX(1.0 - vec_distance_cosine(d.embedding, ?)) AS score
            FROM {table} d
            JOIN actions a ON a.id = d.action_id
            WHERE a.tenant_id = ?
              AND a.deleted_at IS NULL
              AND d.embedding IS NOT NULL
              {scope}
        """
        params: list[Any] = [pack_embedding(query_embedding), tenant_id, *scope_params]
        if not include_archived:
            sql += " AND a.archived_at IS NULL"
        if candidate_action_ids:
            sql += f" AND a.id IN ({placeholders(len(candidate_action_ids))})"
            params.extend(candidate_action_ids)
        sql += " GROUP BY a.id ORDER BY score DESC LIMIT ?"
        params.append(top_k)

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        rows = await self._read(_run)
        return [(r[0], min(1.0, max(0.0, float(r[1])))) for r in rows]

    async def get_nearest_domain_value(
        self,
        tenant_id: str,
        domain: str,
        query_embedding: list[float],
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> tuple[str, float] | None:
        if domain not in DOMAINS:
            raise ValueError(f"domain must be one of {DOMAINS}, got {domain!r}")
        table = _domain_table(domain)
        scope, scope_params = scope_sql(
            "a", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT d.value, (1.0 - vec_distance_cosine(d.embedding, ?)) AS score
            FROM {table} d
            JOIN actions a ON a.id = d.action_id
            WHERE a.tenant_id = ?
              AND a.archived_at IS NULL
              AND a.deleted_at IS NULL
              AND d.embedding IS NOT NULL
              {scope}
            ORDER BY score DESC
            LIMIT 1
        """
        params = [pack_embedding(query_embedding), tenant_id, *scope_params]

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchone()

        row = await self._read(_run)
        return (row[0], min(1.0, max(0.0, float(row[1])))) if row is not None else None

    async def activate_by_text(
        self,
        tenant_id: str,
        query_embedding: list[float],
        top_k: int = 50,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, float]]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT id, (1.0 - vec_distance_cosine(text_embedding, ?)) AS score
            FROM actions
            WHERE tenant_id = ?
              AND text_embedding IS NOT NULL
              AND deleted_at IS NULL
              {scope}
        """
        params: list[Any] = [pack_embedding(query_embedding), tenant_id, *scope_params]
        if not include_archived:
            sql += " AND archived_at IS NULL"
        sql += " ORDER BY score DESC LIMIT ?"
        params.append(top_k)

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        rows = await self._read(_run)
        return [(r[0], min(1.0, max(0.0, float(r[1])))) for r in rows]

    async def filter_by_field(
        self,
        tenant_id: str,
        field: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[int]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT id FROM actions
            WHERE tenant_id = ? AND field = ?
              AND archived_at IS NULL AND deleted_at IS NULL
              {scope}
        """

        async def _run(conn):
            return await (
                await conn.execute(sql, (tenant_id, field, *scope_params))
            ).fetchall()

        return [r[0] for r in await self._read(_run)]

    async def list_action_ids(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[int]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT id FROM actions
            WHERE tenant_id = ?
              AND archived_at IS NULL AND deleted_at IS NULL
              {scope}
            ORDER BY id
        """

        async def _run(conn):
            return await (
                await conn.execute(sql, (tenant_id, *scope_params))
            ).fetchall()

        return [r[0] for r in await self._read(_run)]

    async def get_linked_action_ids(
        self,
        tenant_id: str,
        action_ids: list[int],
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> dict[int, list[int]]:
        if not action_ids:
            return {}
        out: dict[int, list[int]] = {aid: [] for aid in action_ids}
        ph = placeholders(len(action_ids))
        sql = f"""
            SELECT l.action_id_1, l.action_id_2
            FROM action_links l
            JOIN actions a1 ON a1.id = l.action_id_1
            JOIN actions a2 ON a2.id = l.action_id_2
            WHERE a1.tenant_id = ? AND a2.tenant_id = ?
              AND a1.archived_at IS NULL AND a1.deleted_at IS NULL
              AND a2.archived_at IS NULL AND a2.deleted_at IS NULL
              AND (l.action_id_1 IN ({ph}) OR l.action_id_2 IN ({ph}))
        """
        params: list[Any] = [tenant_id, tenant_id, *action_ids, *action_ids]
        if namespace_id is not None:
            sql += " AND a1.namespace_id = ? AND a2.namespace_id = ?"
            params.extend([namespace_id, namespace_id])
        elif agent_id is not None:
            sql += """
              AND a1.agent_id = ? AND a1.namespace_id IS NULL
              AND a2.agent_id = ? AND a2.namespace_id IS NULL
            """
            params.extend([agent_id, agent_id])

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        for id1, id2 in await self._read(_run):
            if id1 in out:
                out[id1].append(id2)
            if id2 in out:
                out[id2].append(id1)
        return out

    async def get_action_subgraphs(
        self, tenant_id: str, action_ids: list[int]
    ) -> list[dict]:
        if not action_ids:
            return []
        ph = placeholders(len(action_ids))

        async def _run(conn):
            rows = await (
                await conn.execute(
                    f"""
                    SELECT id, action_text, field, agent_id, namespace_id, provenance
                    FROM actions
                    WHERE tenant_id = ? AND id IN ({ph}) AND deleted_at IS NULL
                    """,
                    (tenant_id, *action_ids),
                )
            ).fetchall()
            action_map = {
                r["id"]: {
                    "id": r["id"],
                    "action_text": r["action_text"],
                    "field": r["field"] or "",
                    "agent_id": r["agent_id"],
                    "namespace_id": r["namespace_id"],
                    "provenance": load_json(r["provenance"]),
                    "goals": [],
                    "entities": [],
                    "emotional_valence": [],
                    "temporal_scope": [],
                    "constraints": [],
                }
                for r in rows
            }
            for tname in DOMAIN_TABLES:
                domain = tname.replace("action_", "")
                for action_id, value in await (
                    await conn.execute(
                        f"SELECT action_id, value FROM {tname} "
                        f"WHERE action_id IN ({ph})",
                        action_ids,
                    )
                ).fetchall():
                    if action_id in action_map:
                        action_map[action_id][domain].append(value)
            return action_map

        action_map = await self._read(_run)
        return [action_map[aid] for aid in action_ids if aid in action_map]

    async def get_action_metadata(
        self, tenant_id: str, action_ids: list[int]
    ) -> dict[int, tuple]:
        if not action_ids:
            return {}
        ph = placeholders(len(action_ids))

        async def _run(conn):
            return await (
                await conn.execute(
                    f"""
                    SELECT id, salience, retrieval_count, created_at,
                           last_retrieved_at, replayed_at, provenance,
                           CASE WHEN {protected_sql("actions")} THEN 1 ELSE 0 END
                    FROM actions
                    WHERE tenant_id = ? AND id IN ({ph})
                    """,
                    (tenant_id, tenant_id, *action_ids),
                )
            ).fetchall()

        rows = await self._read(_run)
        return {
            r[0]: (
                float(r[1]),
                int(r[2]),
                parse_dt(r[3]),
                parse_dt(r[4]),
                parse_dt(r[5]),
                resolve_confidence(load_json(r[6])),
                bool(r[7]),
            )
            for r in rows
        }

    async def record_retrievals(self, tenant_id: str, action_ids: list[int]) -> None:
        if not action_ids:
            return
        ph = placeholders(len(action_ids))

        async def _run(conn):
            await conn.execute(
                f"""
                UPDATE actions
                SET retrieval_count = retrieval_count + 1, last_retrieved_at = ?
                WHERE tenant_id = ? AND id IN ({ph})
                """,
                (utc_now(), tenant_id, *action_ids),
            )

        await self._write(_run)

    async def get_consolidation_candidates(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        limit: int = 500,
    ) -> list[tuple]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT id, salience, retrieval_count, created_at, last_retrieved_at,
                   replayed_at, provenance
            FROM actions
            WHERE tenant_id = ?
              AND archived_at IS NULL AND deleted_at IS NULL
              AND NOT {protected_sql("actions")}
              {scope}
            ORDER BY COALESCE(last_retrieved_at, created_at) ASC
            LIMIT ?
        """
        params = [tenant_id, tenant_id, *scope_params, limit]

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        rows = await self._read(_run)
        return [
            (
                r[0],
                float(r[1]),
                int(r[2]),
                parse_dt(r[3]),
                parse_dt(r[4]),
                parse_dt(r[5]),
                (load_json(r[6]) or {}).get("source_type") == "derived",
            )
            for r in rows
        ]

    async def get_queries_for_actions(
        self, tenant_id: str, action_ids: list[int], *, limit: int = 50
    ) -> list[dict]:
        if not action_ids:
            return []
        ph = placeholders(len(action_ids))

        async def _run(conn):
            return await (
                await conn.execute(
                    f"""
                    SELECT DISTINCT q.id, q.query_text, q.query_rf
                    FROM query_logs q
                    JOIN retrieval_results r ON r.query_log_id = q.id
                    WHERE q.tenant_id = ? AND r.action_id IN ({ph})
                    ORDER BY q.id DESC
                    LIMIT ?
                    """,
                    (tenant_id, *action_ids, limit),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [{"query_text": r[1], "query_rf": load_json(r[2])} for r in rows]

    async def list_supersession_facts(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[dict]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )

        async def _run(conn):
            rows = await (
                await conn.execute(
                    f"""
                    SELECT id, action_text, created_at,
                           CASE WHEN {protected_sql("actions")} THEN 1 ELSE 0 END
                    FROM actions
                    WHERE tenant_id = ?
                      AND archived_at IS NULL AND deleted_at IS NULL
                      {scope}
                    ORDER BY created_at ASC, id ASC
                    """,
                    (tenant_id, tenant_id, *scope_params),
                )
            ).fetchall()
            if not rows:
                return []
            ids = [row[0] for row in rows]
            tags: dict[int, list[str]] = {action_id: [] for action_id in ids}
            ph = placeholders(len(ids))
            for domain in LINKING_DOMAINS:
                table = _domain_table(domain)
                value_rows = await (
                    await conn.execute(
                        f"SELECT action_id, value FROM {table} "
                        f"WHERE action_id IN ({ph})",
                        ids,
                    )
                ).fetchall()
                for action_id, value in value_rows:
                    if action_id in tags and value:
                        tags[action_id].append(value)
            return [
                {
                    "id": row[0],
                    "text": row[1],
                    "created_at": parse_dt(row[2]),
                    "pinned": bool(row[3]),
                    "tags": tags.get(row[0], []),
                }
                for row in rows
            ]

        return await self._read(_run)

    async def list_rederive_batch(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        after_id: int = 0,
        limit: int = 25,
    ) -> list[dict]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )

        async def _run(conn):
            return await (
                await conn.execute(
                    f"""
                    SELECT id, action_text, created_at FROM actions
                    WHERE tenant_id = ?
                      AND archived_at IS NULL AND deleted_at IS NULL
                      AND id > ?
                      {scope}
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (tenant_id, after_id, *scope_params, limit),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [
            {"id": row[0], "text": row[1], "created_at": parse_dt(row[2])}
            for row in rows
        ]

    async def replace_memory_frame(
        self,
        tenant_id: str,
        action_id: int,
        value_embeddings_by_domain: "ValueEmbeddingsByDomain",
        *,
        field: str | None,
        salience: float,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> bool:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )

        async def _run(conn):
            found = await (
                await conn.execute(
                    f"""
                    SELECT id FROM actions
                    WHERE tenant_id = ? AND id = ?
                      AND archived_at IS NULL AND deleted_at IS NULL
                      {scope}
                    """,
                    (tenant_id, action_id, *scope_params),
                )
            ).fetchone()
            if found is None:
                return False
            await conn.execute(
                """
                UPDATE actions SET field = ?, salience = ?
                WHERE id = ? AND tenant_id = ?
                """,
                (field or None, salience, action_id, tenant_id),
            )
            for domain in DOMAINS:
                table = _domain_table(domain)
                await conn.execute(
                    f"DELETE FROM {table} WHERE action_id = ?", (action_id,)
                )
                for value_str, embedding in (
                    value_embeddings_by_domain.get(domain) or []
                ):
                    await conn.execute(
                        (
                            f"INSERT INTO {table} "
                            "(action_id, value, embedding) VALUES (?, ?, ?)"
                        ),
                        (action_id, value_str, pack_embedding(embedding)),
                    )
            return True

        return await self._write(_run)

    async def rebuild_scope_links(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> int:
        from .links import pairs_from_shared_tags

        facts = await self.list_supersession_facts(
            tenant_id, agent_id=agent_id, namespace_id=namespace_id
        )
        ids = [fact["id"] for fact in facts]
        pairs = pairs_from_shared_tags(
            [(fact["id"], set(fact["tags"])) for fact in facts]
        )

        async def _run(conn):
            if ids:
                ph = placeholders(len(ids))
                await conn.execute(
                    f"""
                    DELETE FROM action_links
                    WHERE action_id_1 IN ({ph}) OR action_id_2 IN ({ph})
                    """,
                    (*ids, *ids),
                )
            for left, right in pairs:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO action_links (action_id_1, action_id_2)
                    VALUES (?, ?)
                    """,
                    (left, right),
                )

        await self._write(_run)
        return len(pairs)

    async def archive_actions(
        self,
        tenant_id: str,
        action_ids: list[int],
        *,
        actor: str | None = None,
        reason: str | None = None,
        related_memory_id: int | None = None,
        actor_key_id: int | None = None,
    ) -> int:
        from ._sqlite_receipts import _write_event
        from .receipts import DEFAULT_ARCHIVE_REASON, clean_reason

        if not action_ids:
            return 0
        reason = clean_reason(reason, default=DEFAULT_ARCHIVE_REASON)
        ph = placeholders(len(action_ids))

        async def _run(conn):
            rows = await (
                await conn.execute(
                    f"""
                    UPDATE actions SET archived_at = ?
                    WHERE tenant_id = ? AND id IN ({ph})
                      AND archived_at IS NULL AND deleted_at IS NULL
                      AND NOT {protected_sql("actions")}
                    RETURNING id
                    """,
                    (utc_now(), tenant_id, *action_ids, tenant_id),
                )
            ).fetchall()
            archived_ids = [row[0] for row in rows]
            for archived_id in archived_ids:
                await _write_event(
                    conn,
                    tenant_id,
                    archived_id,
                    "archive",
                    actor_agent=actor,
                    actor_key_id=actor_key_id,
                    reason=reason,
                    related_memory_id=related_memory_id,
                )
            return len(archived_ids)

        return await self._write(_run)

    async def add_derivations(
        self,
        tenant_id: str,
        derived_id: int,
        source_ids: list[int],
        *,
        kind: str = "consolidation",
        run_id: str | None = None,
    ) -> int:
        rows = [sid for sid in dict.fromkeys(source_ids) if sid != derived_id]
        if not rows:
            return 0

        async def _run(conn):
            inserted = 0
            now = utc_now()
            for sid in rows:
                cur = await conn.execute(
                    """
                    INSERT OR IGNORE INTO memory_derivations (
                        tenant_id, derived_id, source_id, kind, run_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (tenant_id, derived_id, sid, kind, run_id, now),
                )
                if await cur.fetchone() is not None:
                    inserted += 1
            return inserted

        return await self._write(_run)

    async def demote_cluster(
        self,
        tenant_id: str,
        gist_id: int,
        source_ids: list[int],
        *,
        run_id: str | None = None,
        inherit_to: list[int] | None = None,
        kind: str = "consolidation",
        not_retrieved_since: datetime | None = None,
        actor: str | None = None,
        reason: str | None = None,
    ) -> tuple[int, int]:
        neighbor_ids = [n for n in dict.fromkeys(inherit_to or []) if n != gist_id]
        edge_sources = [sid for sid in dict.fromkeys(source_ids) if sid != gist_id]

        async def _run(conn):
            gist_owned = await (
                await conn.execute(
                    """
                    SELECT COUNT(*) FROM actions
                    WHERE tenant_id = ? AND id = ?
                      AND archived_at IS NULL AND deleted_at IS NULL
                    """,
                    (tenant_id, gist_id),
                )
            ).fetchone()
            if not gist_owned[0]:
                return 0, 0
            if not_retrieved_since is not None and source_ids:
                cutoff = not_retrieved_since
                if isinstance(cutoff, str):
                    cutoff = parse_dt(cutoff)
                if cutoff.tzinfo is None:
                    cutoff = cutoff.replace(tzinfo=UTC)
                ph = placeholders(len(source_ids))
                rehearsed = await (
                    await conn.execute(
                        f"""
                        SELECT COUNT(*) FROM actions
                        WHERE tenant_id = ? AND id IN ({ph})
                          AND last_retrieved_at > ?
                        """,
                        (tenant_id, *source_ids, cutoff.isoformat()),
                    )
                ).fetchone()
                if rehearsed[0]:
                    return 0, 0
            if source_ids:
                ph = placeholders(len(source_ids))
                protected = await (
                    await conn.execute(
                        f"""
                        SELECT COUNT(*) FROM actions
                        WHERE tenant_id = ? AND id IN ({ph})
                          AND {protected_sql("actions")}
                        """,
                        (tenant_id, *source_ids, tenant_id),
                    )
                ).fetchone()
                if protected[0]:
                    return 0, 0
                archived_rows = await (
                    await conn.execute(
                        f"""
                        UPDATE actions SET archived_at = ?
                        WHERE tenant_id = ? AND id IN ({ph})
                          AND archived_at IS NULL AND deleted_at IS NULL
                        RETURNING id
                        """,
                        (utc_now(), tenant_id, *source_ids),
                    )
                ).fetchall()
            else:
                archived_rows = []
            archived_ids = [row[0] for row in archived_rows]
            archived = len(archived_ids)
            if archived == 0:
                return 0, 0
            from ._sqlite_receipts import _write_event
            from .receipts import DREAM_MERGE_REASON, clean_reason

            merge_reason = clean_reason(reason, default=DREAM_MERGE_REASON)
            now = utc_now()
            for source_id in archived_ids:
                await _write_event(
                    conn,
                    tenant_id,
                    source_id,
                    "merge",
                    actor_agent=actor or "dream",
                    reason=merge_reason,
                    related_memory_id=gist_id,
                )
            for sid in edge_sources:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO memory_derivations (
                        tenant_id, derived_id, source_id, kind, run_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (tenant_id, gist_id, sid, kind, run_id, now),
                )
            links_inherited = 0
            if neighbor_ids:
                ph = placeholders(len(neighbor_ids))
                owned = {
                    r[0]
                    for r in await (
                        await conn.execute(
                            f"""
                            SELECT id FROM actions
                            WHERE tenant_id = ? AND id IN ({ph})
                            """,
                            (tenant_id, *neighbor_ids),
                        )
                    ).fetchall()
                }
                for neighbor_id in neighbor_ids:
                    if neighbor_id not in owned:
                        continue
                    lo, hi = sorted((gist_id, neighbor_id))
                    await conn.execute(
                        """
                        INSERT OR IGNORE INTO action_links (action_id_1, action_id_2)
                        VALUES (?, ?)
                        """,
                        (lo, hi),
                    )
                    links_inherited += 1
            return archived, links_inherited

        return await self._write(_run)

    async def record_replays(self, tenant_id: str, action_ids: list[int]) -> None:
        if not action_ids:
            return
        ph = placeholders(len(action_ids))

        async def _run(conn):
            await conn.execute(
                f"""
                UPDATE actions SET replayed_at = ?
                WHERE tenant_id = ? AND id IN ({ph})
                """,
                (utc_now(), tenant_id, *action_ids),
            )

        await self._write(_run)

    async def start_dream_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        lease_hours: float = 2.0,
    ) -> bool:
        cutoff = (datetime.now(UTC) - timedelta(hours=lease_hours)).isoformat()

        async def _expire(conn):
            await conn.execute(
                """
                UPDATE dream_runs
                SET status = 'failed', finished_at = ?
                WHERE tenant_id = ?
                  AND COALESCE(agent_id, '') = COALESCE(?, '')
                  AND COALESCE(namespace_id, '') = COALESCE(?, '')
                  AND status = 'running'
                  AND started_at < ?
                """,
                (utc_now(), tenant_id, agent_id, namespace_id, cutoff),
            )

        await self._write(_expire)
        try:

            async def _insert(conn):
                await conn.execute(
                    """
                    INSERT INTO dream_runs (
                        run_id, tenant_id, agent_id, namespace_id, status,
                        started_at, pending_gist_ids
                    ) VALUES (?, ?, ?, ?, 'running', ?, '[]')
                    """,
                    (run_id, tenant_id, agent_id, namespace_id, utc_now()),
                )

            await self._write(_insert)
        except Exception:
            return False
        return True

    async def get_active_dream_run_id(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> str | None:
        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    SELECT run_id FROM dream_runs
                    WHERE tenant_id = ?
                      AND COALESCE(agent_id, '') = COALESCE(?, '')
                      AND COALESCE(namespace_id, '') = COALESCE(?, '')
                      AND status = 'running'
                    """,
                    (tenant_id, agent_id, namespace_id),
                )
            ).fetchone()
            return row[0] if row else None

        return await self._read(_run)

    async def record_pending_gist(
        self, tenant_id: str, run_id: str, gist_id: int
    ) -> None:
        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    SELECT pending_gist_ids FROM dream_runs
                    WHERE tenant_id = ? AND run_id = ?
                    """,
                    (tenant_id, run_id),
                )
            ).fetchone()
            pending = load_json(row[0]) if row else []
            if not isinstance(pending, list):
                pending = []
            pending.append(gist_id)
            await conn.execute(
                """
                UPDATE dream_runs SET pending_gist_ids = ?
                WHERE tenant_id = ? AND run_id = ?
                """,
                (dump_json(pending), tenant_id, run_id),
            )

        await self._write(_run)

    async def finish_dream_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        status: str,
        report: dict | None = None,
    ) -> None:
        async def _run(conn):
            await conn.execute(
                """
                UPDATE dream_runs
                SET status = ?, finished_at = ?, report = ?
                WHERE tenant_id = ? AND run_id = ?
                """,
                (status, utc_now(), dump_json(report), tenant_id, run_id),
            )

        await self._write(_run)

    def _dream_dict(self, row) -> dict:
        return {
            "run_id": row["run_id"],
            "agent_id": row["agent_id"],
            "namespace_id": str(row["namespace_id"]) if row["namespace_id"] else None,
            "status": row["status"],
            "started_at": iso_or_none(row["started_at"]),
            "finished_at": iso_or_none(row["finished_at"]),
            "report": load_json(row["report"]),
        }

    async def get_dream_run(self, tenant_id: str, run_id: str) -> dict | None:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT run_id, agent_id, namespace_id, status, started_at,
                           finished_at, report
                    FROM dream_runs
                    WHERE tenant_id = ? AND run_id = ?
                    """,
                    (tenant_id, run_id),
                )
            ).fetchone()

        row = await self._read(_run)
        if row is None:
            return None
        return self._dream_dict(row)

    async def list_dream_runs(
        self,
        tenant_id: str,
        *,
        namespace_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        sql = """
            SELECT run_id, agent_id, namespace_id, status, started_at,
                   finished_at, report
            FROM dream_runs WHERE tenant_id = ?
        """
        params: list[Any] = [tenant_id]
        if namespace_id is not None:
            sql += " AND namespace_id = ?"
            params.append(namespace_id)
        elif agent_id is not None:
            sql += " AND agent_id = ? AND namespace_id IS NULL"
            params.append(agent_id)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        return [self._dream_dict(row) for row in await self._read(_run)]

    async def find_stale_dream_runs(
        self, tenant_id: str, *, older_than_hours: float = 2.0
    ) -> list[dict]:
        cutoff = (datetime.now(UTC) - timedelta(hours=older_than_hours)).isoformat()

        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT run_id, pending_gist_ids, status FROM dream_runs
                    WHERE tenant_id = ?
                      AND (
                        (status = 'running' AND started_at < ?)
                        OR (status = 'failed' AND pending_gist_ids != '[]')
                      )
                    """,
                    (tenant_id, cutoff),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [
            {
                "run_id": r[0],
                "pending_gist_ids": list(load_json(r[1]) or []),
                "status": r[2],
            }
            for r in rows
        ]

    async def clear_pending_gists(self, tenant_id: str, run_id: str) -> None:
        async def _run(conn):
            await conn.execute(
                """
                UPDATE dream_runs SET pending_gist_ids = '[]'
                WHERE tenant_id = ? AND run_id = ?
                """,
                (tenant_id, run_id),
            )

        await self._write(_run)

    async def get_run_derived_ids(self, tenant_id: str, run_id: str) -> set[int]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT DISTINCT derived_id FROM memory_derivations
                    WHERE tenant_id = ? AND run_id = ?
                    """,
                    (tenant_id, run_id),
                )
            ).fetchall()

        return {r[0] for r in await self._read(_run)}

    async def list_tenants(self) -> list[str]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT tenant_id FROM actions
                    WHERE archived_at IS NULL AND deleted_at IS NULL
                    UNION
                    SELECT tenant_id FROM dream_runs
                    WHERE status = 'running' OR pending_gist_ids != '[]'
                    """
                )
            ).fetchall()

        return sorted({r[0] for r in await self._read(_run)})

    async def list_agents(self, tenant_id: str) -> list[str]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT DISTINCT agent_id FROM actions
                    WHERE tenant_id = ? AND agent_id != ?
                    ORDER BY agent_id
                    """,
                    (tenant_id, DREAM_AGENT_SENTINEL),
                )
            ).fetchall()

        return [row[0] for row in await self._read(_run)]

    async def list_recent_actions(
        self,
        tenant_id: str,
        top_k: int = 10,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, str, datetime | None]]:
        scope, scope_params = scope_sql(
            "actions", agent_id=agent_id, namespace_id=namespace_id
        )
        sql = f"""
            SELECT id, action_text, created_at FROM actions
            WHERE tenant_id = ? AND deleted_at IS NULL
              {scope}
        """
        params: list[Any] = [tenant_id, *scope_params]
        if not include_archived:
            sql += " AND archived_at IS NULL"
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(top_k)

        async def _run(conn):
            return await (await conn.execute(sql, params)).fetchall()

        rows = await self._read(_run)
        return [(r[0], r[1], parse_dt(r[2])) for r in rows]


def iso_or_none(value) -> str | None:
    parsed = parse_dt(value)
    return parsed.isoformat() if parsed else None
