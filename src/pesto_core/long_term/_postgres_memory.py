"""Memory persistence and activation queries (PostgresMemoryStore mixin).

Implements the ``MemoryStorage`` protocol: action rows, per-domain value
embeddings, two-hop links, domain activation, and retrieval bookkeeping.
Every query filters by ``tenant_id`` — sole deliberate exception:
``list_tenants`` (cross-tenant sweep enumeration, ADR-016), which is never
reachable from the request path. Adding another exception requires an ADR.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from loguru import logger
from sqlalchemy import delete, func, insert, select, text, union, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from ..reference_frame.schemas import DOMAINS, LINKING_DOMAINS
from .links import shares_any_tag
from .pins import action_is_protected
from .salience import resolve_confidence
from .schema import (
    DOMAIN_TABLES,
    DREAM_AGENT_SENTINEL,
    action_links,
    actions,
    dream_runs,
    get_domain_table,
    memory_derivations,
    query_logs,
    retrieval_results,
    tenants,
    topic_gist_versions,
    topic_memories,
    topics,
)
from .stance import may_link

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from ..memory_base.schemas import Memory
    from .store import ValueEmbeddingsByDomain


class _UnderivedFenceLostError(Exception):
    """The underived delete's second check found provenance. Roll back the scrub."""


class PostgresMemoryOps:
    """Mixin: memory rows + activation. Expects ``self._engine``."""

    _engine: "AsyncEngine"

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

        async with self._engine.begin() as conn:
            # Upsert tenant
            await conn.execute(
                pg_insert(tenants)
                .values(tenant_id=tenant_id)
                .on_conflict_do_nothing(index_elements=["tenant_id"])
            )

            action_values: dict[str, Any] = dict(
                tenant_id=tenant_id,
                agent_id=agent_id,
                action_text=action_text,
                field=field,
                salience=salience,
            )
            if namespace_id is not None:
                action_values["namespace_id"] = namespace_id
            if text_embedding is not None:
                action_values["text_embedding"] = text_embedding
            # Epistemic provenance (ADR-017): persisted verbatim; resolved to
            # effective confidence at read/score time, never here.
            if memory.provenance is not None:
                action_values["provenance"] = memory.provenance.model_dump()

            # Insert action, get new id
            action_id = (
                await conn.execute(
                    pg_insert(actions).values(**action_values).returning(actions.c.id)
                )
            ).scalar_one()

            # Insert domain value embeddings
            for domain in DOMAINS:
                domain_table = get_domain_table(domain)
                values = value_embeddings_by_domain.get(domain) or []
                for value_str, embedding in values:
                    await conn.execute(
                        insert(domain_table).values(
                            action_id=action_id,
                            value=value_str,
                            embedding=embedding,
                        )
                    )

            # Two-hop links: associate this action with any existing live
            # action that shares a linking-domain value (a goal, an entity,
            # or a constraint). Overlap includes a whole-word span
            # ("risotto" inside "mushroom risotto") and the exact markers
            # "job" and "identity". temporal_scope is excluded because
            # past/present/future would link nearly every memory.
            # emotional_valence is excluded for the same reason: a shared
            # "positive" is a feeling, not a shared subject. Valence stays
            # searchable through its own retrieval channel
            # (apply_valence_weight_cap). See long_term/links.py.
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
                for domain in LINKING_DOMAINS:
                    domain_table = get_domain_table(domain)
                    scoped = actions.alias("a")
                    existing_q = (
                        select(domain_table.c.action_id, domain_table.c.value)
                        .join(scoped, scoped.c.id == domain_table.c.action_id)
                        .where(domain_table.c.action_id != action_id)
                        .where(scoped.c.tenant_id == tenant_id)
                        # Live memories only — a new memory never links to a
                        # dormant one (links to archived rows would silently
                        # bridge it back into spreading activation).
                        .where(scoped.c.archived_at.is_(None))
                        .where(scoped.c.deleted_at.is_(None))
                    )
                    if namespace_id is not None:
                        existing_q = existing_q.where(
                            scoped.c.namespace_id == namespace_id
                        )
                    elif agent_id is not None:
                        # agent_id is provenance-only on namespace-scoped rows
                        # (namespace-scoping invariant): an agent-scoped memory
                        # must never link across the scope boundary.
                        existing_q = existing_q.where(
                            scoped.c.agent_id == agent_id
                        ).where(scoped.c.namespace_id.is_(None))
                    for other_id, value in (await conn.execute(existing_q)).fetchall():
                        if value:
                            other_tags.setdefault(other_id, set()).add(value)
            other_meta: dict[int, tuple[str, dict | None]] = {}
            if other_tags:
                meta_rows = (
                    await conn.execute(
                        select(
                            actions.c.id,
                            actions.c.action_text,
                            actions.c.provenance,
                        ).where(actions.c.id.in_(list(other_tags)))
                    )
                ).fetchall()
                other_meta = {
                    row[0]: (row[1] or "", row[2] if isinstance(row[2], dict) else None)
                    for row in meta_rows
                }
            new_prov = (
                memory.provenance.model_dump()
                if memory.provenance is not None
                else None
            )
            linked_ids: set[int] = set()
            for other_id, tags in other_tags.items():
                if not shares_any_tag(new_tags, tags):
                    continue
                other_text, other_prov = other_meta.get(other_id, ("", None))
                if not may_link(action_text, other_text, new_prov, other_prov):
                    continue
                linked_ids.add(other_id)
                # store link with lower id first to satisfy the CHECK constraint
                aid1 = min(action_id, other_id)
                aid2 = max(action_id, other_id)
                await conn.execute(
                    pg_insert(action_links)
                    .values(action_id_1=aid1, action_id_2=aid2)
                    .on_conflict_do_nothing(
                        index_elements=["action_id_1", "action_id_2"]
                    )
                )

            if topic_id is not None:
                # Same transaction as the action insert: a retry cannot attach
                # a duplicate memory, and a missing topic rolls the insert back.
                topic_row = (
                    await conn.execute(
                        select(topics.c.id, topics.c.namespace_id).where(
                            topics.c.id == topic_id,
                            topics.c.tenant_id == tenant_id,
                        )
                    )
                ).one_or_none()
                if topic_row is None:
                    raise ValueError(f"topic {topic_id} is not in tenant {tenant_id!r}")
                topic_namespace = (
                    str(topic_row[1]) if topic_row[1] is not None else None
                )
                if topic_namespace != namespace_id:
                    raise ValueError(
                        "topic namespace does not match the memory namespace"
                    )
                await conn.execute(
                    pg_insert(topic_memories)
                    .values(
                        topic_id=topic_id,
                        action_id=action_id,
                        attached_by_agent=agent_id,
                    )
                    .on_conflict_do_nothing(index_elements=["topic_id", "action_id"])
                )
                # Same transaction as the attach: a crash cannot leave a
                # member without a rebuild request. A claim already in
                # progress stays processing and is marked dirty so its
                # finish re-queues instead of dropping this source.
                await conn.execute(
                    text(
                        """
                        UPDATE topics SET
                          rebuild_dirty = true,
                          rebuild_state = CASE
                            WHEN rebuild_state = 'processing' THEN 'processing'
                            ELSE 'pending'
                          END,
                          updated_at = now()
                        WHERE id = :topic_id
                        """
                    ),
                    {"topic_id": topic_id},
                )

        logger.debug(
            "Persisted memory action_id={} tenant_id={} namespace_id={}",
            action_id,
            tenant_id,
            namespace_id,
        )
        # Audit info for the add_events trail (LIT-039); callers may ignore it.
        return {
            "action_id": action_id,
            "links_created": len(linked_ids),
            "linked_action_ids": sorted(linked_ids),
        }

    async def add_link(
        self, tenant_id: str, action_id_1: int, action_id_2: int
    ) -> bool:
        """Insert one two-hop association edge (ADR-015 REM link discovery).

        Both memories must belong to ``tenant_id``. Stored with the ordered
        constraint (id_1 < id_2); idempotent (ON CONFLICT DO NOTHING).
        Returns True iff a new edge was inserted.
        """
        if action_id_1 == action_id_2:
            return False
        lo, hi = sorted((action_id_1, action_id_2))
        async with self._engine.begin() as conn:
            # Guard: both endpoints must be this tenant's (no cross-tenant links).
            owned = (
                await conn.execute(
                    select(func.count())
                    .select_from(actions)
                    .where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id.in_((lo, hi)),
                    )
                )
            ).scalar()
            if owned != 2:
                return False
            result = await conn.execute(
                pg_insert(action_links)
                .values(action_id_1=lo, action_id_2=hi)
                .on_conflict_do_nothing(index_elements=["action_id_1", "action_id_2"])
            )
        return (result.rowcount or 0) > 0

    async def find_memories_by_source_prefix(
        self,
        tenant_id: str,
        namespace_id: str,
        source_prefix: str,
    ) -> list[dict]:
        """Actions whose provenance ``source_id`` starts with ``source_prefix``.

        Includes archived rows. The wiki importer uses this to recognize a
        memory it already wrote, including one a later dream pass archived.
        The prefix is matched literally.
        """
        if source_prefix == "":
            return []
        async with self._engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        text(
                            """
                            SELECT id, action_text, provenance, archived_at,
                                   pinned_at
                            FROM actions
                            WHERE tenant_id = :tenant_id
                              AND namespace_id = CAST(:namespace_id AS uuid)
                              AND jsonb_typeof(provenance) = 'object'
                              AND left(provenance->>'source_id', :n) = :prefix
                            ORDER BY id ASC
                            """
                        ),
                        {
                            "tenant_id": tenant_id,
                            "namespace_id": namespace_id,
                            "n": len(source_prefix),
                            "prefix": source_prefix,
                        },
                    )
                )
                .mappings()
                .all()
            )
        found = []
        for row in rows:
            provenance = row["provenance"] or {}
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
        # Soft delete. The row stays so it can be restored. Pinned rows and
        # gist versions are retained. ``agent_id`` set keeps a bound caller
        # on that agent's rows. A miss, another agent, an already-deleted
        # row, and a protected row all return False.
        from ._postgres_receipts import _write_event
        from .receipts import DEFAULT_DELETE_REASON, clean_reason

        reason = clean_reason(reason, default=DEFAULT_DELETE_REASON)
        owned = [
            actions.c.tenant_id == tenant_id,
            actions.c.id == action_id,
            actions.c.deleted_at.is_(None),
        ]
        if agent_id is not None:
            owned.append(actions.c.agent_id == agent_id)
        try:
            async with self._engine.begin() as conn:
                protected = (
                    await conn.execute(
                        select(actions.c.id).where(
                            *owned,
                            action_is_protected(actions, tenant_id),
                        )
                    )
                ).first()
                if protected is not None:
                    return False
                # Gist versions are ON DELETE RESTRICT. A soft delete must
                # fail closed the same way, or a historical gist would vanish
                # from the topic while the version row still points at it.
                version = (
                    await conn.execute(
                        select(topic_gist_versions.c.id).where(
                            topic_gist_versions.c.gist_action_id == action_id
                        )
                    )
                ).first()
                if version is not None:
                    return False
                deleted = (
                    await conn.execute(
                        update(actions)
                        .where(*owned)
                        .values(deleted_at=func.now())
                        .returning(actions.c.id)
                    )
                ).first()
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
        except IntegrityError:
            return False

    async def delete_memory_if_underived(self, tenant_id: str, action_id: int) -> bool:
        # The underived check and the delete stay in one transaction. The row
        # is locked first, so a demotion that commits provenance cannot land
        # between the scrub and the delete. Protected rows are excluded so
        # the janitor cannot delete a pin or the current gist of a pinned
        # topic. Text copied onto the receipt trail is scrubbed before the
        # row goes; if the delete then loses the fence, the scrub rolls back.
        from ._postgres_receipts import scrub_memory_text

        underived = (
            ~select(memory_derivations.c.derived_id)
            .where(memory_derivations.c.derived_id == action_id)
            .exists()
        )
        owned = (
            actions.c.id == action_id,
            actions.c.tenant_id == tenant_id,
            ~action_is_protected(actions, tenant_id),
            underived,
        )
        try:
            async with self._engine.begin() as conn:
                locked = (
                    await conn.execute(
                        select(actions.c.id).where(*owned).with_for_update()
                    )
                ).first()
                if locked is None:
                    return False
                await scrub_memory_text(conn, tenant_id, [action_id])
                result = await conn.execute(delete(actions).where(*owned))
                if not result.rowcount:
                    raise _UnderivedFenceLostError()
            return True
        except (_UnderivedFenceLostError, IntegrityError):
            return False

    async def delete_all_memories(
        self, tenant_id: str, *, agent_id: str | None = None
    ) -> int:
        """Delete all actions for this tenant/agent.

        Domain rows are removed by CASCADE.
        Returns the number of actions deleted.
        """
        stmt = delete(actions).where(actions.c.tenant_id == tenant_id)
        if agent_id is not None:
            stmt = stmt.where(actions.c.agent_id == agent_id)
        targeted = select(actions.c.id).where(actions.c.tenant_id == tenant_id)
        if agent_id is not None:
            targeted = targeted.where(actions.c.agent_id == agent_id)
        async with self._engine.begin() as conn:
            # Gist versions reference actions with ON DELETE RESTRICT. An
            # explicit wipe clears those pointers first. Ordinary gist updates
            # never take this path — they archive the previous summary.
            await conn.execute(
                update(topics)
                .where(
                    topics.c.tenant_id == tenant_id,
                    topics.c.current_gist_id.in_(targeted),
                )
                .values(current_gist_id=None)
            )
            await conn.execute(
                delete(topic_gist_versions).where(
                    topic_gist_versions.c.gist_action_id.in_(targeted)
                )
            )
            ids = [row[0] for row in (await conn.execute(targeted)).fetchall()]
            from ._postgres_receipts import scrub_memory_text

            await scrub_memory_text(conn, tenant_id, ids)
            result = await conn.execute(stmt)
        return result.rowcount

    async def delete_private_memories(self, tenant_id: str, agent_id: str) -> int:
        """Delete one agent's private memories. Rows in a namespace stay."""
        private = (
            actions.c.tenant_id == tenant_id,
            actions.c.agent_id == agent_id,
            actions.c.namespace_id.is_(None),
        )
        targeted = select(actions.c.id).where(*private)
        async with self._engine.begin() as conn:
            await conn.execute(
                update(topics)
                .where(
                    topics.c.tenant_id == tenant_id,
                    topics.c.current_gist_id.in_(targeted),
                )
                .values(current_gist_id=None)
            )
            await conn.execute(
                delete(topic_gist_versions).where(
                    topic_gist_versions.c.gist_action_id.in_(targeted)
                )
            )
            ids = [row[0] for row in (await conn.execute(targeted)).fetchall()]
            from ._postgres_receipts import scrub_memory_text

            await scrub_memory_text(conn, tenant_id, ids)
            result = await conn.execute(delete(actions).where(*private))
        return result.rowcount

    # -- queries -------------------------------------------------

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

        domain_table = get_domain_table(domain)
        a = actions.alias("a")
        dist_expr = domain_table.c.embedding.cosine_distance(query_embedding)

        q = (
            select(a.c.id, func.max(1 - dist_expr).label("score"))
            .select_from(domain_table.join(a, a.c.id == domain_table.c.action_id))
            .where(a.c.tenant_id == tenant_id)
            .where(a.c.deleted_at.is_(None))
            .group_by(a.c.id)
            .order_by(func.max(1 - dist_expr).desc())
            .limit(top_k)
        )
        if not include_archived:
            # Dormant memories leave current search. A past question asks
            # for the earlier value, so that path sets include_archived.
            q = q.where(a.c.archived_at.is_(None))
        if namespace_id is not None:
            q = q.where(a.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(a.c.agent_id == agent_id).where(a.c.namespace_id.is_(None))
        if candidate_action_ids:
            q = q.where(a.c.id.in_(candidate_action_ids))

        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return [(r[0], float(r[1])) for r in rows]

    async def get_nearest_domain_value(
        self,
        tenant_id: str,
        domain: str,
        query_embedding: list[float],
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> tuple[str, float] | None:
        """Nearest stored value string in this domain and scope (LIT-043).

        Value-level sibling of activate_by_domain (no per-action MAX):
        returns (value, cosine_similarity) or None when the scope has no
        rows. Scoping matches all reads: namespace set -> namespace scope;
        else agent scope with namespace_id IS NULL. Always tenant-filtered.
        """
        if domain not in DOMAINS:
            raise ValueError(f"domain must be one of {DOMAINS}, got {domain!r}")

        domain_table = get_domain_table(domain)
        a = actions.alias("a")
        dist_expr = domain_table.c.embedding.cosine_distance(query_embedding)
        q = (
            select(domain_table.c.value, (1 - dist_expr).label("score"))
            .select_from(domain_table.join(a, a.c.id == domain_table.c.action_id))
            .where(a.c.tenant_id == tenant_id)
            .where(a.c.archived_at.is_(None))
            .where(a.c.deleted_at.is_(None))
            .order_by((1 - dist_expr).desc())
            .limit(1)
        )
        if namespace_id is not None:
            q = q.where(a.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(a.c.agent_id == agent_id).where(a.c.namespace_id.is_(None))

        async with self._engine.connect() as conn:
            row = (await conn.execute(q)).fetchone()
        return (row[0], float(row[1])) if row is not None else None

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
        dist_expr = actions.c.text_embedding.cosine_distance(query_embedding)
        q = (
            select(actions.c.id, (1 - dist_expr).label("score"))
            .where(actions.c.tenant_id == tenant_id)
            .where(actions.c.text_embedding.is_not(None))
            .where(actions.c.deleted_at.is_(None))
            .order_by((1 - dist_expr).desc())
            .limit(top_k)
        )
        if not include_archived:
            q = q.where(actions.c.archived_at.is_(None))
        if namespace_id is not None:
            q = q.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )

        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return [(r[0], float(r[1])) for r in rows]

    async def filter_by_field(
        self,
        tenant_id: str,
        field: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[int]:
        q = select(actions.c.id).where(
            actions.c.tenant_id == tenant_id,
            actions.c.field == field,
            actions.c.archived_at.is_(None),
            actions.c.deleted_at.is_(None),
        )
        if namespace_id is not None:
            q = q.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )
        async with self._engine.connect() as conn:
            return [r[0] for r in (await conn.execute(q)).fetchall()]

    async def list_action_ids(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[int]:
        q = (
            select(actions.c.id)
            .where(actions.c.tenant_id == tenant_id)
            .where(actions.c.archived_at.is_(None))
            .where(actions.c.deleted_at.is_(None))
            .order_by(actions.c.id)
        )
        if namespace_id is not None:
            q = q.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )
        async with self._engine.connect() as conn:
            return [r[0] for r in (await conn.execute(q)).fetchall()]

    async def get_linked_action_ids(
        self,
        tenant_id: str,
        action_ids: list[int],
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> dict[int, list[int]]:
        """Two-hop links: for each action_id, return linked action_ids."""
        if not action_ids:
            return {}
        out: dict[int, list[int]] = {aid: [] for aid in action_ids}

        a1 = actions.alias("a1")
        a2 = actions.alias("a2")
        q = (
            select(action_links.c.action_id_1, action_links.c.action_id_2)
            .join(a1, a1.c.id == action_links.c.action_id_1)
            .join(a2, a2.c.id == action_links.c.action_id_2)
            .where(a1.c.tenant_id == tenant_id)
            .where(a2.c.tenant_id == tenant_id)
            # Dormant endpoints don't count as neighbors: an archived neighbor
            # would otherwise contribute 0.0 to the link-bonus mean (diluting
            # its surviving neighbors — the opposite of link inheritance) and
            # REM could re-link the live graph to archived rows.
            .where(a1.c.archived_at.is_(None))
            .where(a1.c.deleted_at.is_(None))
            .where(a2.c.archived_at.is_(None))
            .where(a2.c.deleted_at.is_(None))
            .where(
                action_links.c.action_id_1.in_(action_ids)
                | action_links.c.action_id_2.in_(action_ids)
            )
        )
        if namespace_id is not None:
            q = q.where(a1.c.namespace_id == namespace_id).where(
                a2.c.namespace_id == namespace_id
            )
        elif agent_id is not None:
            # namespace_id IS NULL on both endpoints: agent_id alone is not a
            # scope (it is provenance on namespace rows) — without this an
            # agent-scoped dream saw namespace rows by the same author as
            # neighbors and wrote links across the scope boundary.
            q = (
                q.where(a1.c.agent_id == agent_id)
                .where(a1.c.namespace_id.is_(None))
                .where(a2.c.agent_id == agent_id)
                .where(a2.c.namespace_id.is_(None))
            )

        async with self._engine.connect() as conn:
            for id1, id2 in (await conn.execute(q)).fetchall():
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

        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(
                        actions.c.id,
                        actions.c.action_text,
                        actions.c.field,
                        actions.c.agent_id,
                        actions.c.namespace_id,
                        actions.c.provenance,
                    ).where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id.in_(action_ids),
                        actions.c.deleted_at.is_(None),
                    )
                )
            ).fetchall()

            action_map = {
                r[0]: {
                    "id": r[0],
                    "action_text": r[1],
                    "field": r[2] or "",
                    "agent_id": r[3],
                    "namespace_id": r[4],
                    "provenance": r[5],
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
                domain_table = get_domain_table(tname)
                for action_id, value in (
                    await conn.execute(
                        select(domain_table.c.action_id, domain_table.c.value).where(
                            domain_table.c.action_id.in_(action_ids)
                        )
                    )
                ).fetchall():
                    if action_id in action_map:
                        action_map[action_id][domain].append(value)

        return [action_map[aid] for aid in action_ids if aid in action_map]

    async def get_action_metadata(
        self, tenant_id: str, action_ids: list[int]
    ) -> dict[
        int,
        tuple[
            float,
            int,
            datetime | None,
            datetime | None,
            datetime | None,
            float | None,
        ],
    ]:
        """Return {action_id: (salience, retrieval_count, created_at,
        last_retrieved_at, replayed_at, confidence)}.

        last_retrieved_at drives rehearsal-aware decay (ADR-015 Phase 1): a
        recently-retrieved memory ages from its retrieval time, not creation.
        replayed_at is the bounded dream-replay refresh (Phase 2 step 5).
        confidence is resolved from the provenance payload at read time
        (ADR-017) — retuning EVIDENCE_K never rewrites rows; None = neutral.
        """
        if not action_ids:
            return {}
        protected = action_is_protected(actions, tenant_id).label("pinned")
        q = select(
            actions.c.id,
            actions.c.salience,
            actions.c.retrieval_count,
            actions.c.created_at,
            actions.c.last_retrieved_at,
            actions.c.replayed_at,
            actions.c.provenance,
            protected,
        ).where(
            actions.c.tenant_id == tenant_id,
            actions.c.id.in_(action_ids),
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return {
            r[0]: (
                float(r[1]),
                int(r[2]),
                r[3],
                r[4],
                r[5],
                resolve_confidence(r[6]),
                bool(r[7]),
            )
            for r in rows
        }

    async def record_retrievals(self, tenant_id: str, action_ids: list[int]) -> None:
        """Increment retrieval_count and update last_retrieved_at."""
        if not action_ids:
            return
        async with self._engine.begin() as conn:
            await conn.execute(
                actions.update()
                .where(
                    actions.c.tenant_id == tenant_id,
                    actions.c.id.in_(action_ids),
                )
                .values(
                    retrieval_count=actions.c.retrieval_count + 1,
                    last_retrieved_at=func.now(),
                )
            )

    # --- Consolidation / forgetting (ADR-015) ---------------------------------

    async def get_consolidation_candidates(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        limit: int = 500,
    ) -> list[
        tuple[
            int,
            float,
            int,
            datetime | None,
            datetime | None,
            datetime | None,
            bool,
        ]
    ]:
        """Return live actions' scoring metadata for a dream pass.

        Rows are ordered by the rehearsal-aware age basis
        (coalesce(last_retrieved_at, created_at)) ascending — oldest-untouched
        first — so the caller sees the memories nearest dormancy without
        scanning the whole corpus. Only live rows (archived_at IS NULL) and the
        given scope are returned. The caller computes memory_strength() and
        applies the dormancy threshold; scoring stays in one place (salience.py).
        The trailing is_derived flag (provenance source_type = "derived") feeds
        the gist retention class (ADR-020) — a fact about how the row came to
        exist, not a caller-asserted trust scalar. Deliberately no confidence
        element (ADR-017 as amended, PR #73 review): the sweep ranks by
        usage-only strength — caller-asserted trust affects surfacing at
        retrieval, never durability.
        """
        basis = func.coalesce(actions.c.last_retrieved_at, actions.c.created_at)
        q = (
            select(
                actions.c.id,
                actions.c.salience,
                actions.c.retrieval_count,
                actions.c.created_at,
                actions.c.last_retrieved_at,
                actions.c.replayed_at,
                actions.c.provenance,
            )
            .where(actions.c.tenant_id == tenant_id)
            .where(actions.c.archived_at.is_(None))
            .where(actions.c.deleted_at.is_(None))
            # Pinned memories and current gists of pinned topics are not
            # dormancy candidates. They stay out of the percentile too.
            .where(~action_is_protected(actions, tenant_id))
            .order_by(basis.asc())
            .limit(limit)
        )
        if namespace_id is not None:
            q = q.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return [
            (
                r[0],
                float(r[1]),
                int(r[2]),
                r[3],
                r[4],
                r[5],
                (r[6] or {}).get("source_type") == "derived",
            )
            for r in rows
        ]

    async def get_queries_for_actions(
        self, tenant_id: str, action_ids: list[int], *, limit: int = 50
    ) -> list[dict]:
        """Historical queries that retrieved any of these memories.

        Powers the replay-validation gate (ADR-015 Phase 2): before demoting a
        memory, we re-run the queries that used to surface it against the
        post-consolidation store. Returns most-recent-first
        [{"query_text": str, "query_rf": dict | None}]; deduped by query_log id.
        """
        if not action_ids:
            return []
        q = (
            select(
                query_logs.c.id,
                query_logs.c.query_text,
                query_logs.c.query_rf,
            )
            .select_from(
                query_logs.join(
                    retrieval_results,
                    retrieval_results.c.query_log_id == query_logs.c.id,
                )
            )
            .where(query_logs.c.tenant_id == tenant_id)
            .where(retrieval_results.c.action_id.in_(action_ids))
            .distinct()
            .order_by(query_logs.c.id.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return [{"query_text": r[1], "query_rf": r[2]} for r in rows]

    async def list_supersession_facts(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> list[dict]:
        """Live memories in one scope, with linking tags and pin state.

        Tags are goals, entities, and constraints only. Used by dream
        supersession and by link rebuild. Archived rows are omitted.
        """
        protected = action_is_protected(actions, tenant_id).label("pinned")
        query = (
            select(
                actions.c.id,
                actions.c.action_text,
                actions.c.created_at,
                protected,
            )
            .where(
                actions.c.tenant_id == tenant_id,
                actions.c.archived_at.is_(None),
                actions.c.deleted_at.is_(None),
            )
            .order_by(actions.c.created_at.asc(), actions.c.id.asc())
        )
        if namespace_id is not None:
            query = query.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            query = query.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).fetchall()
            if not rows:
                return []
            ids = [row[0] for row in rows]
            tags: dict[int, list[str]] = {action_id: [] for action_id in ids}
            for domain in LINKING_DOMAINS:
                table = get_domain_table(domain)
                value_rows = (
                    await conn.execute(
                        select(table.c.action_id, table.c.value).where(
                            table.c.action_id.in_(ids)
                        )
                    )
                ).fetchall()
                for action_id, value in value_rows:
                    if action_id in tags and value:
                        tags[action_id].append(value)
        return [
            {
                "id": row[0],
                "text": row[1],
                "created_at": row[2],
                "pinned": bool(row[3]),
                "tags": tags.get(row[0], []),
            }
            for row in rows
        ]

    async def list_rederive_batch(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        after_id: int = 0,
        limit: int = 25,
    ) -> list[dict]:
        """Live memories with id greater than after_id, oldest id first.

        The cursor makes a rebuild resumable. Text and created_at are
        returned so the caller can leave them untouched.
        """
        query = (
            select(actions.c.id, actions.c.action_text, actions.c.created_at)
            .where(
                actions.c.tenant_id == tenant_id,
                actions.c.archived_at.is_(None),
                actions.c.deleted_at.is_(None),
                actions.c.id > after_id,
            )
            .order_by(actions.c.id.asc())
            .limit(limit)
        )
        if namespace_id is not None:
            query = query.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            query = query.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).fetchall()
        return [{"id": row[0], "text": row[1], "created_at": row[2]} for row in rows]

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
        """Replace domain rows, field, and salience for one live memory.

        The action id, text, created_at, pin, retrieval counters, namespace,
        agent, and sentence embedding stay as they are. Returns False when
        the row is missing, archived, or outside the scope.
        """
        async with self._engine.begin() as conn:
            scope = [
                actions.c.tenant_id == tenant_id,
                actions.c.id == action_id,
                actions.c.archived_at.is_(None),
                actions.c.deleted_at.is_(None),
            ]
            if namespace_id is not None:
                scope.append(actions.c.namespace_id == namespace_id)
            elif agent_id is not None:
                scope.append(actions.c.agent_id == agent_id)
                scope.append(actions.c.namespace_id.is_(None))
            found = (await conn.execute(select(actions.c.id).where(*scope))).first()
            if found is None:
                return False
            await conn.execute(
                actions.update()
                .where(actions.c.id == action_id, actions.c.tenant_id == tenant_id)
                .values(field=(field or None), salience=salience)
            )
            for domain in DOMAINS:
                table = get_domain_table(domain)
                await conn.execute(delete(table).where(table.c.action_id == action_id))
                values = value_embeddings_by_domain.get(domain) or []
                for value_str, embedding in values:
                    await conn.execute(
                        insert(table).values(
                            action_id=action_id,
                            value=value_str,
                            embedding=embedding,
                        )
                    )
        return True

    async def rebuild_scope_links(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> int:
        """Drop links touching this scope's live memories and recreate them.

        Recreation uses the linking-tag overlap rules (exact, whole-word
        span, and the job and identity markers). Valence and time do not
        qualify. Idempotent.
        """
        from .links import pairs_from_shared_tags

        facts = await self.list_supersession_facts(
            tenant_id, agent_id=agent_id, namespace_id=namespace_id
        )
        ids = [fact["id"] for fact in facts]
        pairs = pairs_from_shared_tags(
            [(fact["id"], set(fact["tags"])) for fact in facts]
        )
        async with self._engine.begin() as conn:
            if ids:
                await conn.execute(
                    delete(action_links).where(
                        action_links.c.action_id_1.in_(ids)
                        | action_links.c.action_id_2.in_(ids)
                    )
                )
            for left, right in pairs:
                await conn.execute(
                    pg_insert(action_links)
                    .values(action_id_1=left, action_id_2=right)
                    .on_conflict_do_nothing(
                        index_elements=["action_id_1", "action_id_2"]
                    )
                )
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
        """Soft-archive (demote) memories — set archived_at (ADR-015 Phase 2).

        Idempotent: already-archived and soft-deleted rows are skipped.
        Returns the number of rows newly archived. Never deletes. Each newly
        archived row gets an archive receipt with the actor and reason.
        """
        from ._postgres_receipts import _write_event
        from .receipts import DEFAULT_ARCHIVE_REASON, clean_reason

        if not action_ids:
            return 0
        reason = clean_reason(reason, default=DEFAULT_ARCHIVE_REASON)
        async with self._engine.begin() as conn:
            archived_ids = [
                row[0]
                for row in (
                    await conn.execute(
                        actions.update()
                        .where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_(action_ids),
                            actions.c.archived_at.is_(None),
                            actions.c.deleted_at.is_(None),
                            ~action_is_protected(actions, tenant_id),
                        )
                        .values(archived_at=func.now())
                        .returning(actions.c.id)
                    )
                ).fetchall()
            ]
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

    async def add_derivations(
        self,
        tenant_id: str,
        derived_id: int,
        source_ids: list[int],
        *,
        kind: str = "consolidation",
        run_id: str | None = None,
    ) -> int:
        """Record provenance edges: derived_id was synthesized from source_ids.

        Idempotent on the (derived_id, source_id) unique pair. Returns the number
        of edges inserted. ``run_id`` traces which dream pass produced this
        derivation (ADR-015 #adr-review, 2026-07-07).
        """
        rows = [
            {
                "tenant_id": tenant_id,
                "derived_id": derived_id,
                "source_id": sid,
                "kind": kind,
                "run_id": run_id,
            }
            for sid in dict.fromkeys(source_ids)  # dedupe, preserve order
            if sid != derived_id
        ]
        if not rows:
            return 0
        async with self._engine.begin() as conn:
            # rowcount is -1 for a multi-VALUES INSERT under psycopg3, so the
            # inserted edges are counted via RETURNING instead.
            result = await conn.execute(
                pg_insert(memory_derivations)
                .values(rows)
                .on_conflict_do_nothing(index_elements=["derived_id", "source_id"])
                .returning(memory_derivations.c.id)
            )
            inserted = len(result.fetchall())
        return inserted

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
        """Atomically demote a gate-validated cluster behind its gist.

        Archive + provenance + inherited links commit in ONE transaction, so
        the governing invariant (nothing demoted without a covering gist) is
        enforced by the database rather than call order — a crash can never
        leave sources archived without provenance or with half-inherited
        links. The gist FK also protects against a zombie pass: if the janitor
        already deleted the gist, the provenance insert fails and the whole
        demotion rolls back, leaving the sources live.

        ``not_retrieved_since``: all-or-nothing rehearsal guard. The dreamer
        measures strength once at scan start, then spends several LLM calls
        per cluster — a source a live query rehearsed in that window is no
        longer the weak memory the gate validated. If ANY source has
        last_retrieved_at newer than this timestamp, nothing is demoted and
        (0, 0) is returned; the caller keeps the sources and drops the gist.

        Returns (0, 0) without writing provenance or links when no source was
        archived (raced by another pass, or the rehearsal guard fired) — a
        gist that demoted nothing must not acquire derivation rows, or the
        janitor would treat it as a committed consolidation.
        """
        edge_rows = [
            {
                "tenant_id": tenant_id,
                "derived_id": gist_id,
                "source_id": sid,
                "kind": kind,
                "run_id": run_id,
            }
            for sid in dict.fromkeys(source_ids)
            if sid != gist_id
        ]
        neighbor_ids = [n for n in dict.fromkeys(inherit_to or []) if n != gist_id]
        async with self._engine.begin() as conn:
            # Defense in depth: the gist must be this tenant's live memory
            # (callers already create it under this tenant).
            gist_owned = (
                await conn.execute(
                    select(func.count())
                    .select_from(actions)
                    .where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id == gist_id,
                        actions.c.archived_at.is_(None),
                        actions.c.deleted_at.is_(None),
                    )
                )
            ).scalar()
            if not gist_owned:
                return 0, 0
            if not_retrieved_since is not None:
                rehearsed = (
                    await conn.execute(
                        select(func.count())
                        .select_from(actions)
                        .where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_(source_ids),
                            actions.c.last_retrieved_at > not_retrieved_since,
                        )
                    )
                ).scalar()
                if rehearsed:
                    return 0, 0
            # All-or-nothing pin guard: one protected source keeps the whole
            # cluster live. The dreamer drops the uncommitted gist; a later
            # pass can still consolidate the unprotected members once the
            # pin is no longer in the candidate set.
            protected = (
                await conn.execute(
                    select(func.count())
                    .select_from(actions)
                    .where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id.in_(source_ids),
                        action_is_protected(actions, tenant_id),
                    )
                )
            ).scalar()
            if protected:
                return 0, 0
            archived_ids = [
                row[0]
                for row in (
                    await conn.execute(
                        actions.update()
                        .where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_(source_ids),
                            actions.c.archived_at.is_(None),
                            actions.c.deleted_at.is_(None),
                        )
                        .values(archived_at=func.now())
                        .returning(actions.c.id)
                    )
                ).fetchall()
            ]
            archived = len(archived_ids)
            if archived == 0:
                return 0, 0
            from ._postgres_receipts import _write_event
            from .receipts import DREAM_MERGE_REASON, clean_reason

            merge_reason = clean_reason(reason, default=DREAM_MERGE_REASON)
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
            if edge_rows:
                await conn.execute(
                    pg_insert(memory_derivations)
                    .values(edge_rows)
                    .on_conflict_do_nothing(index_elements=["derived_id", "source_id"])
                )
            links_inherited = 0
            if neighbor_ids:
                # Defense in depth: only link neighbors this tenant owns
                # (callers pass ids from tenant-filtered queries already).
                owned = {
                    r[0]
                    for r in (
                        await conn.execute(
                            select(actions.c.id).where(
                                actions.c.tenant_id == tenant_id,
                                actions.c.id.in_(neighbor_ids),
                            )
                        )
                    ).fetchall()
                }
                for neighbor_id in neighbor_ids:
                    if neighbor_id not in owned:
                        continue
                    lo, hi = sorted((gist_id, neighbor_id))
                    await conn.execute(
                        pg_insert(action_links)
                        .values(action_id_1=lo, action_id_2=hi)
                        .on_conflict_do_nothing(
                            index_elements=["action_id_1", "action_id_2"]
                        )
                    )
                    links_inherited += 1
        return archived, links_inherited

    async def record_replays(self, tenant_id: str, action_ids: list[int]) -> None:
        """Dream-replay strengthening (ADR-015 Phase 2 step 5).

        Sets replayed_at only — never retrieval_count or last_retrieved_at, so
        dream traffic stays distinguishable from real rehearsal and is read at
        REPLAY_WEIGHT (salience.py).
        """
        if not action_ids:
            return
        async with self._engine.begin() as conn:
            await conn.execute(
                actions.update()
                .where(
                    actions.c.tenant_id == tenant_id,
                    actions.c.id.in_(action_ids),
                )
                .values(replayed_at=func.now())
            )

    # --- Dream-run lifecycle (ADR-016 scheduled sweep) ------------------------

    async def start_dream_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        lease_hours: float = 2.0,
    ) -> bool:
        """Open a dream_runs row — or refuse, if this scope is already dreaming.

        Two passes on one scope double-gist every cluster (both persist a gist;
        the loser archives nothing but its gist survives), so 'running' is an
        exclusive per-scope lease enforced by a partial unique index
        (uq_dream_runs_active_scope). A crashed pass's stale row would hold
        that lease forever, so anything older than ``lease_hours`` is expired
        to 'failed' first — the janitor still finds its pending gists (it
        sweeps failed runs too). Returns False when the scope is busy.
        """
        cutoff = datetime.now(UTC) - timedelta(hours=lease_hours)
        scope_filter = (
            dream_runs.c.tenant_id == tenant_id,
            dream_runs.c.agent_id.is_not_distinct_from(agent_id),
            dream_runs.c.namespace_id.is_not_distinct_from(namespace_id),
            dream_runs.c.status == "running",
        )
        async with self._engine.begin() as conn:
            await conn.execute(
                dream_runs.update()
                .where(*scope_filter, dream_runs.c.started_at < cutoff)
                .values(status="failed", finished_at=func.now())
            )
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    dream_runs.insert().values(
                        run_id=run_id,
                        tenant_id=tenant_id,
                        agent_id=agent_id,
                        namespace_id=namespace_id,
                    )
                )
        except IntegrityError:
            return False
        return True

    async def get_active_dream_run_id(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
    ) -> str | None:
        """Find the active lease for a tenant and exact dream scope."""
        async with self._engine.connect() as conn:
            return (
                await conn.execute(
                    select(dream_runs.c.run_id).where(
                        dream_runs.c.tenant_id == tenant_id,
                        dream_runs.c.agent_id.is_not_distinct_from(agent_id),
                        dream_runs.c.namespace_id.is_not_distinct_from(namespace_id),
                        dream_runs.c.status == "running",
                    )
                )
            ).scalar_one_or_none()

    async def record_pending_gist(
        self, tenant_id: str, run_id: str, gist_id: int
    ) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                dream_runs.update()
                .where(
                    dream_runs.c.tenant_id == tenant_id,
                    dream_runs.c.run_id == run_id,
                )
                .values(
                    pending_gist_ids=dream_runs.c.pending_gist_ids.op("||")(
                        func.to_jsonb(gist_id)
                    )
                )
            )

    async def finish_dream_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        status: str,
        report: dict | None = None,
    ) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                dream_runs.update()
                .where(
                    dream_runs.c.tenant_id == tenant_id,
                    dream_runs.c.run_id == run_id,
                )
                .values(status=status, finished_at=func.now(), report=report)
            )

    async def get_dream_run(self, tenant_id: str, run_id: str) -> dict | None:
        """Return one tenant-scoped dream run and its persisted report."""
        async with self._engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(
                            dream_runs.c.run_id,
                            dream_runs.c.agent_id,
                            dream_runs.c.namespace_id,
                            dream_runs.c.status,
                            dream_runs.c.started_at,
                            dream_runs.c.finished_at,
                            dream_runs.c.report,
                        ).where(
                            dream_runs.c.tenant_id == tenant_id,
                            dream_runs.c.run_id == run_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return {
            "run_id": row["run_id"],
            "agent_id": row["agent_id"],
            "namespace_id": str(row["namespace_id"]) if row["namespace_id"] else None,
            "status": row["status"],
            "started_at": row["started_at"].isoformat() if row["started_at"] else None,
            "finished_at": row["finished_at"].isoformat()
            if row["finished_at"]
            else None,
            "report": row["report"],
        }

    async def list_dream_runs(
        self,
        tenant_id: str,
        *,
        namespace_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """Newest stored dream runs for one tenant.

        ``namespace_id`` keeps one space. With no namespace, ``agent_id``
        keeps that agent's private runs (Only you). Neither returns the
        tenant's recent runs.
        """
        q = select(
            dream_runs.c.run_id,
            dream_runs.c.agent_id,
            dream_runs.c.namespace_id,
            dream_runs.c.status,
            dream_runs.c.started_at,
            dream_runs.c.finished_at,
            dream_runs.c.report,
        ).where(dream_runs.c.tenant_id == tenant_id)
        if namespace_id is not None:
            q = q.where(dream_runs.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(
                dream_runs.c.agent_id == agent_id,
                dream_runs.c.namespace_id.is_(None),
            )
        q = q.order_by(dream_runs.c.started_at.desc()).limit(limit)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).mappings().all()
        return [
            {
                "run_id": row["run_id"],
                "agent_id": row["agent_id"],
                "namespace_id": (
                    str(row["namespace_id"]) if row["namespace_id"] else None
                ),
                "status": row["status"],
                "started_at": (
                    row["started_at"].isoformat() if row["started_at"] else None
                ),
                "finished_at": (
                    row["finished_at"].isoformat() if row["finished_at"] else None
                ),
                "report": row["report"],
            }
            for row in rows
        ]

    async def find_stale_dream_runs(
        self, tenant_id: str, *, older_than_hours: float = 2.0
    ) -> list[dict]:
        """Dead runs whose pending gists may need cleanup.

        Two shapes of death: a run still 'running' past its lease (hard kill —
        no exception path ran), and a run already marked 'failed' that still
        carries pending gist ids (its own failure-path cleanup didn't finish,
        e.g. the process died during cleanup, or an older writer never cleaned
        up at all). Failed runs are returned regardless of age — they are
        terminal, so there is no lease to respect; the janitor clears their
        pending list so they are not rescanned every sweep.
        """
        cutoff = datetime.now(UTC) - timedelta(hours=older_than_hours)
        q = select(
            dream_runs.c.run_id, dream_runs.c.pending_gist_ids, dream_runs.c.status
        ).where(
            dream_runs.c.tenant_id == tenant_id,
            ((dream_runs.c.status == "running") & (dream_runs.c.started_at < cutoff))
            | (
                (dream_runs.c.status == "failed")
                & (dream_runs.c.pending_gist_ids != text("'[]'::jsonb"))
            ),
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return [
            {"run_id": r[0], "pending_gist_ids": list(r[1] or []), "status": r[2]}
            for r in rows
        ]

    async def clear_pending_gists(self, tenant_id: str, run_id: str) -> None:
        """Empty a run's pending list after the janitor (or the dreamer's own
        failure path) has resolved every id on it — cleaned runs must not be
        rescanned on every sweep."""
        async with self._engine.begin() as conn:
            await conn.execute(
                dream_runs.update()
                .where(
                    dream_runs.c.tenant_id == tenant_id,
                    dream_runs.c.run_id == run_id,
                )
                .values(pending_gist_ids=text("'[]'::jsonb"))
            )

    async def get_run_derived_ids(self, tenant_id: str, run_id: str) -> set[int]:
        q = (
            select(memory_derivations.c.derived_id)
            .where(
                memory_derivations.c.tenant_id == tenant_id,
                memory_derivations.c.run_id == run_id,
            )
            .distinct()
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return {r[0] for r in rows}

    async def list_tenants(self) -> list[str]:
        """Distinct tenant_ids with live memories OR unresolved dream runs,
        sorted (dream sweep).

        Necessarily unscoped — it enumerates the tenants themselves; every
        downstream call re-applies tenant_id. Includes tenants whose corpus is
        fully archived or emptied but who still have a 'running' row or
        uncollected pending gists: they no longer accumulate memories, but the
        janitor must still visit them.
        """
        live = select(actions.c.tenant_id).where(
            actions.c.archived_at.is_(None),
            actions.c.deleted_at.is_(None),
        )
        unresolved = select(dream_runs.c.tenant_id).where(
            (dream_runs.c.status == "running")
            | (dream_runs.c.pending_gist_ids != text("'[]'::jsonb"))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(union(live, unresolved))).fetchall()
        return sorted({r[0] for r in rows})

    async def list_agents(self, tenant_id: str) -> list[str]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(actions.c.agent_id)
                    .where(actions.c.tenant_id == tenant_id)
                    # The dream sentinel authors namespace gists; it is not an
                    # agent space and must not surface via /agents.
                    .where(actions.c.agent_id != DREAM_AGENT_SENTINEL)
                    .distinct()
                    .order_by(actions.c.agent_id)
                )
            ).fetchall()
        return [row[0] for row in rows]

    async def list_recent_actions(
        self,
        tenant_id: str,
        top_k: int = 10,
        *,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[int, str, datetime | None]]:
        q = (
            select(actions.c.id, actions.c.action_text, actions.c.created_at)
            .where(actions.c.tenant_id == tenant_id)
            .order_by(actions.c.created_at.desc())
            .limit(top_k)
        )
        # Soft-deleted rows stay out of listings. include_archived is the
        # window into the archive, not into the trash.
        q = q.where(actions.c.deleted_at.is_(None))
        if not include_archived:
            # Dormant memories leave listings too (ADR-015 Phase 1) — the
            # explicit flag is the audit/restore path into the archive.
            q = q.where(actions.c.archived_at.is_(None))
        if namespace_id is not None:
            q = q.where(actions.c.namespace_id == namespace_id)
        elif agent_id is not None:
            q = q.where(actions.c.agent_id == agent_id).where(
                actions.c.namespace_id.is_(None)
            )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()
        return [(r[0], r[1], r[2]) for r in rows]
