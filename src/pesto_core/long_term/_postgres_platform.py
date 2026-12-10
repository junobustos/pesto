"""Platform concerns: API keys, usage logs, query logs (PostgresMemoryStore mixin).

Implements the ``PlatformStorage`` protocol: key lookup/creation/revocation,
rate-limit counting and retrieval observability
(query logs + memory traces). Logging methods are best-effort — they never
raise, so an observability fault cannot break the request path.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from loguru import logger
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .schema import (
    action_links,
    actions,
    add_events,
    api_keys,
    memory_inbox,
    memory_relations,
    query_logs,
    retrieval_results,
    tenants,
    usage_logs,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


class PostgresPlatformOps:
    """Mixin: API keys, usage metering, query observability.

    Expects ``self._engine``; ``get_memory_trace`` also calls
    ``self.get_action_subgraphs`` from the memory-ops mixin.
    """

    _engine: "AsyncEngine"

    async def get_service_status(self, tenant_id: str) -> dict:
        """Check database connectivity, migration revision, and tenant inbox."""
        async with self._engine.connect() as conn:
            revision = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one_or_none()
            pending = (
                await conn.execute(
                    select(func.count())
                    .select_from(memory_inbox)
                    .where(
                        memory_inbox.c.tenant_id == tenant_id,
                        memory_inbox.c.status == "pending",
                    )
                )
            ).scalar_one()
        return {"db": True, "migration_revision": revision, "inbox_pending": pending}

    async def lookup_api_key(
        self, key_hash: str
    ) -> tuple[str, int, int | None, str | None] | None:
        """Return (tenant_id, api_key_id, rpm_limit, agent_id) or None.

        ``agent_id`` is None when the key is a tenant-admin key (unbound).
        """
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(
                        api_keys.c.tenant_id,
                        api_keys.c.id,
                        api_keys.c.requests_per_minute,
                        api_keys.c.agent_id,
                    ).where(
                        api_keys.c.key_hash == key_hash,
                        api_keys.c.revoked_at.is_(None),
                    )
                )
            ).first()
        if row is None:
            return None
        agent_id = row[3] or None
        return (row[0], row[1], row[2], agent_id)

    async def create_api_key(
        self,
        tenant_id: str,
        key_hash: str,
        label: str,
        *,
        agent_id: str | None = None,
    ) -> int:
        """Store a hashed API key, creating the tenant row if needed.

        Single transaction. The plaintext key is never persisted — callers
        hash before passing it in. ``agent_id=None`` (or blank) stores a
        tenant-admin key; any other id binds the key to that agent.
        """
        if agent_id is not None:
            agent_id = agent_id.strip() or None
        if agent_id is not None and len(agent_id) > 255:
            raise ValueError("agent_id must be at most 255 characters")
        async with self._engine.begin() as conn:
            await conn.execute(
                pg_insert(tenants)
                .values(tenant_id=tenant_id)
                .on_conflict_do_nothing(index_elements=["tenant_id"])
            )
            result = await conn.execute(
                insert(api_keys)
                .values(
                    key_hash=key_hash,
                    tenant_id=tenant_id,
                    label=label,
                    agent_id=agent_id,
                )
                .returning(api_keys.c.id)
            )
            return result.scalar_one()

    async def create_api_key_replacing_label(
        self,
        tenant_id: str,
        key_hash: str,
        label: str,
        *,
        agent_id: str | None = None,
    ) -> int:
        """Revoke this tenant's active keys with ``label``, then insert one key.

        Both writes share one transaction. Other labels and other tenants are
        left unchanged. The plaintext key is never persisted.
        """
        if agent_id is not None:
            agent_id = agent_id.strip() or None
        if agent_id is not None and len(agent_id) > 255:
            raise ValueError("agent_id must be at most 255 characters")
        async with self._engine.begin() as conn:
            await conn.execute(
                pg_insert(tenants)
                .values(tenant_id=tenant_id)
                .on_conflict_do_nothing(index_elements=["tenant_id"])
            )
            await conn.execute(
                update(api_keys)
                .where(
                    api_keys.c.tenant_id == tenant_id,
                    api_keys.c.label == label,
                    api_keys.c.revoked_at.is_(None),
                )
                .values(revoked_at=func.now())
            )
            result = await conn.execute(
                insert(api_keys)
                .values(
                    key_hash=key_hash,
                    tenant_id=tenant_id,
                    label=label,
                    agent_id=agent_id,
                )
                .returning(api_keys.c.id)
            )
            return result.scalar_one()

    async def revoke_api_key(self, key_id: int) -> bool:
        """Set revoked_at = now() for the key. Returns True if found and revoked."""
        async with self._engine.begin() as conn:
            result = await conn.execute(
                update(api_keys)
                .where(api_keys.c.id == key_id, api_keys.c.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
        return result.rowcount > 0

    async def list_api_keys(self, tenant_id: str) -> list[dict]:
        """The tenant's keys, newest first — metadata only, never hashes
        (LIT-074 self-service surface). ``agent_id`` is None for a
        tenant-admin key."""
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(
                        api_keys.c.id,
                        api_keys.c.label,
                        api_keys.c.agent_id,
                        api_keys.c.created_at,
                        api_keys.c.revoked_at,
                    )
                    .where(api_keys.c.tenant_id == tenant_id)
                    .order_by(api_keys.c.id.desc())
                )
            ).fetchall()
        return [
            {
                "id": r[0],
                "label": r[1],
                "agent_id": r[2],
                "created_at": r[3].isoformat() if r[3] else None,
                "revoked_at": r[4].isoformat() if r[4] else None,
            }
            for r in rows
        ]

    async def revoke_tenant_api_key(
        self, tenant_id: str, key_id: int, *, agent_id: str | None = None
    ) -> bool:
        """Tenant-scoped revoke (LIT-074): unlike ``revoke_api_key`` (admin
        script), a caller can only revoke keys belonging to their own tenant.
        True if a live key was revoked."""
        query = update(api_keys).where(
            api_keys.c.id == key_id,
            api_keys.c.tenant_id == tenant_id,
            api_keys.c.revoked_at.is_(None),
        )
        if agent_id is not None:
            query = query.where(api_keys.c.agent_id == agent_id)
        async with self._engine.begin() as conn:
            result = await conn.execute(query.values(revoked_at=func.now()))
        return result.rowcount > 0

    async def list_key_agent_ids(self, tenant_id: str) -> list[str]:
        """Agents with a live key, even when they have stored no memory."""
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(api_keys.c.agent_id)
                    .where(
                        api_keys.c.tenant_id == tenant_id,
                        api_keys.c.agent_id.is_not(None),
                        api_keys.c.revoked_at.is_(None),
                    )
                    .distinct()
                )
            ).fetchall()
        return [row[0] for row in rows if row[0]]

    async def revoke_agent_keys(self, tenant_id: str, agent_id: str) -> int:
        """Revoke every live key bound to this agent. Admin keys are untouched."""
        async with self._engine.begin() as conn:
            result = await conn.execute(
                update(api_keys)
                .where(
                    api_keys.c.tenant_id == tenant_id,
                    api_keys.c.agent_id == agent_id,
                    api_keys.c.revoked_at.is_(None),
                )
                .values(revoked_at=func.now())
            )
        return result.rowcount

    async def count_recent_requests(
        self, api_key_id: int, window_seconds: int = 60
    ) -> int:
        """Count usage_logs rows for this key within the last window_seconds."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
        async with self._engine.connect() as conn:
            result = await conn.execute(
                select(func.count())
                .select_from(usage_logs)
                .where(
                    usage_logs.c.api_key_id == api_key_id,
                    usage_logs.c.timestamp > cutoff,
                )
            )
            return result.scalar() or 0

    async def log_usage(
        self, tenant_id: str, tool: str, api_key_id: int | None
    ) -> None:
        """Insert a usage log row. Best-effort — never raises."""
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    insert(usage_logs).values(
                        tenant_id=tenant_id,
                        tool=tool,
                        api_key_id=api_key_id,
                    )
                )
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
        """Insert a query_logs row plus one retrieval_results row per returned
        memory. Best-effort — never raises so a logging fault cannot break
        retrieval. `results` is the ranked [(action_id, final_score), ...].
        """
        try:
            async with self._engine.begin() as conn:
                row = (
                    await conn.execute(
                        insert(query_logs)
                        .values(
                            tenant_id=tenant_id,
                            agent_id=agent_id,
                            namespace_id=namespace_id,
                            query_text=query_text,
                            query_rf=query_rf,
                            top_k=top_k,
                            result_count=len(results),
                            session_id=session_id,
                        )
                        .returning(query_logs.c.id)
                    )
                ).one()
                if results:
                    await conn.execute(
                        insert(retrieval_results),
                        [
                            {
                                "query_log_id": row[0],
                                "action_id": action_id,
                                "rank": rank,
                                "final_score": score,
                            }
                            for rank, (action_id, score) in enumerate(results)
                        ],
                    )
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
        """Insert one add_events audit row for a persisted memory (LIT-039).

        Best-effort — never raises, so an audit fault cannot break the persist
        path (mirrors ``log_query``'s contract). ``provenance`` (ADR-017) is
        the persist-time snapshot of the memory's epistemic claim — it
        survives later consolidation/archival of the actions row.
        """
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    insert(add_events).values(
                        tenant_id=tenant_id,
                        agent_id=agent_id,
                        namespace_id=namespace_id,
                        action_id=action_id,
                        session_id=session_id,
                        source=source,
                        rf=rf,
                        salience=salience,
                        links_created=links_created,
                        linked_action_ids=linked_action_ids,
                        fragment=fragment,
                        duration_ms=duration_ms,
                        provenance=provenance,
                        api_key_id=api_key_id,
                    )
                )
                if action_id is not None:
                    from ._postgres_receipts import _write_event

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
        """Read the add-side audit trail (LIT-068 viz feed).

        Ascending ``id > since_id`` is the polling cursor; ``descending=True``
        with a small limit answers "what is the current max id". Scope filters
        mirror listing semantics: ``namespace_id`` selects the shared space,
        else ``agent_id`` selects that agent's private adds (namespace IS
        NULL); neither = every add for the tenant.
        """
        q = select(add_events).where(add_events.c.tenant_id == tenant_id)
        if since_id:
            q = q.where(add_events.c.id > since_id)
        if namespace_id is not None:
            q = q.where(add_events.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(add_events.c.agent_id == agent_id).where(
                add_events.c.namespace_id.is_(None)
            )
        q = q.order_by(
            add_events.c.id.desc() if descending else add_events.c.id.asc()
        ).limit(limit)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).mappings().fetchall()
        return [
            {
                "id": r["id"],
                "action_id": r["action_id"],
                "agent_id": r["agent_id"],
                "namespace_id": str(r["namespace_id"]) if r["namespace_id"] else None,
                "source": r["source"],
                "session_id": r["session_id"],
                "rf": r["rf"],
                "salience": r["salience"],
                "links_created": r["links_created"],
                "linked_action_ids": r["linked_action_ids"],
                "fragment": r["fragment"],
                "duration_ms": r["duration_ms"],
                "created_at": (
                    r["created_at"].isoformat() if r["created_at"] else None
                ),
            }
            for r in rows
        ]

    async def get_memory_trace(
        self, tenant_id: str, action_id: int, *, agent_id: str | None = None
    ) -> dict | None:
        """Full retrieval lineage for one memory: its reference frame, every
        query that retrieved it, and its linked (associated) memories.
        Returns None if the action does not belong to the tenant, or when
        ``agent_id`` is set and the row belongs to another agent. The trace
        is not assembled in that case.
        """
        if agent_id is not None:
            async with self._engine.connect() as conn:
                owned = (
                    await conn.execute(
                        select(actions.c.id).where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id == action_id,
                            actions.c.agent_id == agent_id,
                        )
                    )
                ).first()
            if owned is None:
                return None
        subgraphs = await self.get_action_subgraphs(tenant_id, [action_id])
        if not subgraphs:
            return None
        sg = subgraphs[0]

        async with self._engine.connect() as conn:
            meta_row = (
                await conn.execute(
                    select(
                        actions.c.created_at,
                        actions.c.retrieval_count,
                        actions.c.salience,
                        actions.c.last_retrieved_at,
                    ).where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id == action_id,
                    )
                )
            ).first()

            retrieval_rows = (
                await conn.execute(
                    select(
                        query_logs.c.id,
                        query_logs.c.agent_id,
                        query_logs.c.namespace_id,
                        query_logs.c.query_text,
                        query_logs.c.query_rf,
                        query_logs.c.created_at,
                        retrieval_results.c.rank,
                        retrieval_results.c.final_score,
                    )
                    .select_from(
                        retrieval_results.join(
                            query_logs,
                            query_logs.c.id == retrieval_results.c.query_log_id,
                        )
                    )
                    .where(
                        retrieval_results.c.action_id == action_id,
                        query_logs.c.tenant_id == tenant_id,
                    )
                    .order_by(query_logs.c.created_at.desc(), query_logs.c.id.desc())
                )
            ).fetchall()

            # Linked memories — two-hop associations from action_links.
            link_rows = (
                await conn.execute(
                    select(
                        action_links.c.action_id_1, action_links.c.action_id_2
                    ).where(
                        (action_links.c.action_id_1 == action_id)
                        | (action_links.c.action_id_2 == action_id)
                    )
                )
            ).fetchall()
            linked_ids = {(id2 if id1 == action_id else id1) for id1, id2 in link_rows}
            linked_memories: list[dict] = []
            if linked_ids:
                linked_rows = (
                    await conn.execute(
                        select(actions.c.id, actions.c.action_text).where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_(linked_ids),
                        )
                    )
                ).fetchall()
                linked_memories = [{"id": r[0], "text": r[1]} for r in linked_rows]

            # History of an update: this memory supersedes older ones. The
            # older rows may be archived; they stay readable from here.
            replaced_rows = (
                await conn.execute(
                    select(actions.c.id, actions.c.action_text)
                    .select_from(
                        memory_relations.join(
                            actions, actions.c.id == memory_relations.c.to_action_id
                        )
                    )
                    .where(
                        memory_relations.c.tenant_id == tenant_id,
                        memory_relations.c.from_action_id == action_id,
                        memory_relations.c.relation_type == "supersedes",
                        actions.c.tenant_id == tenant_id,
                    )
                    .order_by(actions.c.id.asc())
                )
            ).fetchall()
            replaces = [{"id": row[0], "text": row[1]} for row in replaced_rows]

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
            "created_at": (
                meta_row[0].isoformat() if meta_row and meta_row[0] else None
            ),
            "retrieval_count": int(meta_row[1]) if meta_row else 0,
            "salience": float(meta_row[2]) if meta_row else None,
            "last_retrieved_at": (
                meta_row[3].isoformat() if meta_row and meta_row[3] else None
            ),
            "retrievals": [
                {
                    "query_log_id": r[0],
                    "agent_id": r[1],
                    "namespace_id": str(r[2]) if r[2] else None,
                    "query_text": r[3],
                    "query_rf": r[4],
                    "created_at": r[5].isoformat() if r[5] else None,
                    "rank": r[6],
                    "final_score": r[7],
                }
                for r in retrieval_rows
            ],
            "linked_memories": linked_memories,
            "replaces": replaces,
        }

    async def list_queries(
        self, tenant_id: str, *, limit: int = 50, agent_id: str | None = None
    ) -> list[dict]:
        """Recent queries for the tenant, newest first — powers the inquiry feed."""
        query = select(
            query_logs.c.id,
            query_logs.c.agent_id,
            query_logs.c.namespace_id,
            query_logs.c.query_text,
            query_logs.c.top_k,
            query_logs.c.result_count,
            query_logs.c.created_at,
        ).where(query_logs.c.tenant_id == tenant_id)
        if agent_id is not None:
            query = query.where(query_logs.c.agent_id == agent_id)
        query = query.order_by(
            query_logs.c.created_at.desc(), query_logs.c.id.desc()
        ).limit(limit)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).fetchall()
        return [
            {
                "id": r[0],
                "agent_id": r[1],
                "namespace_id": str(r[2]) if r[2] else None,
                "query_text": r[3],
                "top_k": r[4],
                "result_count": r[5],
                "created_at": r[6].isoformat() if r[6] else None,
            }
            for r in rows
        ]
