"""Topic, gist, pin, and typed-relation queries (PostgresMemoryStore mixin).

Reads are plain SQL: no embedding and no LLM. Gist updates compare-and-swap
``topics.gist_revision`` under a row lock so two writers cannot silently
overwrite each other. The previous gist action is archived and unpinned, and
its version row is kept. Source memories are not modified.

Topic rebuilds are a separate lease on the same row: ``FOR UPDATE SKIP
LOCKED``, a monotonic ``rebuild_generation``, and a finish that matches that
generation. Dream publishes through ``set_topic_gist`` so a manual edit that
wins the revision is not overwritten.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from .schema import (
    EMBEDDING_DIMENSION,
    actions,
    memory_derivations,
    memory_relations,
    topic_gist_versions,
    topic_memories,
    topics,
)
from .topics import (
    TopicError,
    dream_may_overwrite_gist,
    rebuild_fingerprint,
    validate_gist_text,
    validate_relation_type,
    validate_slug,
    validate_title,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


def _iso(value) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _ns(value) -> str | None:
    if value is None:
        return None
    return str(value)


class PostgresTopicOps:
    """Mixin: topics and typed relations. Expects ``self._engine``."""

    _engine: "AsyncEngine"

    async def create_topic(
        self,
        tenant_id: str,
        namespace_id: str,
        slug: str,
        agent_id: str,
        *,
        title: str | None = None,
        pinned: bool = False,
        allow_dream_overwrite: bool = False,
    ) -> dict:
        """Insert a topic. 409 if this namespace already has the slug."""
        slug = validate_slug(slug)
        title = validate_title(title)
        values: dict[str, Any] = {
            "tenant_id": tenant_id,
            "namespace_id": namespace_id,
            "slug": slug,
            "title": title,
            "created_by_agent": agent_id,
            "allow_dream_overwrite": bool(allow_dream_overwrite),
        }
        if pinned:
            values["pinned_at"] = func.now()
        try:
            async with self._engine.begin() as conn:
                row = (
                    (
                        await conn.execute(
                            pg_insert(topics).values(**values).returning(topics)
                        )
                    )
                    .mappings()
                    .one()
                )
        except IntegrityError as exc:
            raise TopicError(
                f"a topic with slug '{slug}' already exists in this namespace",
                status_code=409,
            ) from exc
        return _topic_summary(row)

    async def update_topic(
        self,
        tenant_id: str,
        namespace_id: str,
        slug: str,
        *,
        new_slug: str | None = None,
        title: str | None = None,
        update_title: bool = False,
        allow_dream_overwrite: bool | None = None,
        update_allow_dream_overwrite: bool = False,
    ) -> dict:
        """Rename, retitle, and/or set the dream-overwrite opt-in.

        The topic id, gist, and members stay put.
        """
        slug = validate_slug(slug)
        changes: dict[str, Any] = {"updated_at": func.now()}
        if new_slug is not None:
            changes["slug"] = validate_slug(new_slug)
        if update_title:
            changes["title"] = validate_title(title)
        if update_allow_dream_overwrite:
            changes["allow_dream_overwrite"] = bool(allow_dream_overwrite)
        if len(changes) == 1:
            raise TopicError("nothing to update", status_code=422)
        try:
            async with self._engine.begin() as conn:
                row = (
                    (
                        await conn.execute(
                            update(topics)
                            .where(
                                topics.c.tenant_id == tenant_id,
                                topics.c.namespace_id == namespace_id,
                                topics.c.slug == slug,
                            )
                            .values(**changes)
                            .returning(topics)
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
        except IntegrityError as exc:
            raise TopicError(
                "a topic with that slug already exists in this namespace",
                status_code=409,
            ) from exc
        if row is None:
            raise TopicError("topic not found", status_code=404)
        return _topic_summary(row)

    async def set_topic_pinned(
        self,
        tenant_id: str,
        namespace_id: str,
        slug: str,
        pinned: bool,
    ) -> dict:
        slug = validate_slug(slug)
        async with self._engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        update(topics)
                        .where(
                            topics.c.tenant_id == tenant_id,
                            topics.c.namespace_id == namespace_id,
                            topics.c.slug == slug,
                        )
                        .values(
                            pinned_at=func.now() if pinned else None,
                            updated_at=func.now(),
                        )
                        .returning(topics)
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise TopicError("topic not found", status_code=404)
        return _topic_summary(row)

    async def find_topic(
        self, tenant_id: str, namespace_id: str, slug: str
    ) -> dict | None:
        """Topic summary or None. Does not load gist text or evidence."""
        slug = validate_slug(slug)
        async with self._engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(topics).where(
                            topics.c.tenant_id == tenant_id,
                            topics.c.namespace_id == namespace_id,
                            topics.c.slug == slug,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        return _topic_summary(row)

    async def list_topics(self, tenant_id: str, namespace_id: str) -> list[dict]:
        """Topics in this namespace, ordered by slug. No gist body."""
        async with self._engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        select(topics)
                        .where(
                            topics.c.tenant_id == tenant_id,
                            topics.c.namespace_id == namespace_id,
                        )
                        .order_by(topics.c.slug.asc(), topics.c.id.asc())
                    )
                )
                .mappings()
                .all()
            )
        return [_topic_summary(row) for row in rows]

    async def get_topic(
        self, tenant_id: str, namespace_id: str, slug: str
    ) -> dict | None:
        """Current gist, retained versions, and evidence. SQL only.

        Evidence is every memory attached to the topic, including archived
        ones, ordered by action id. Typed relations that touch the gist or
        any evidence memory are attached to those items. An item is
        ``superseded`` when some ``supersedes`` edge points at it, and
        ``contradicted`` when a ``contradicts`` edge touches it. Untyped
        ``action_links`` are not rewritten and do not appear here.
        """
        slug = validate_slug(slug)
        async with self._engine.connect() as conn:
            topic = (
                (
                    await conn.execute(
                        select(topics).where(
                            topics.c.tenant_id == tenant_id,
                            topics.c.namespace_id == namespace_id,
                            topics.c.slug == slug,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            if topic is None:
                return None
            versions = (
                (
                    await conn.execute(
                        select(topic_gist_versions)
                        .where(topic_gist_versions.c.topic_id == topic["id"])
                        .order_by(
                            topic_gist_versions.c.revision.asc(),
                            topic_gist_versions.c.id.asc(),
                        )
                    )
                )
                .mappings()
                .all()
            )
            evidence_rows = (
                (
                    await conn.execute(
                        select(
                            actions.c.id,
                            actions.c.action_text,
                            actions.c.provenance,
                            actions.c.agent_id,
                            actions.c.created_at,
                            actions.c.pinned_at,
                            actions.c.archived_at,
                        )
                        .select_from(
                            topic_memories.join(
                                actions, actions.c.id == topic_memories.c.action_id
                            )
                        )
                        .where(
                            topic_memories.c.topic_id == topic["id"],
                            actions.c.tenant_id == tenant_id,
                        )
                        .order_by(actions.c.id.asc())
                    )
                )
                .mappings()
                .all()
            )
            gist_row = None
            if topic["current_gist_id"] is not None:
                gist_row = (
                    (
                        await conn.execute(
                            select(
                                actions.c.id,
                                actions.c.action_text,
                                actions.c.provenance,
                                actions.c.agent_id,
                                actions.c.created_at,
                                actions.c.pinned_at,
                                actions.c.archived_at,
                            ).where(
                                actions.c.tenant_id == tenant_id,
                                actions.c.id == topic["current_gist_id"],
                            )
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            related_ids = [row["id"] for row in evidence_rows]
            if gist_row is not None:
                related_ids.append(gist_row["id"])
            relation_rows = []
            if related_ids:
                relation_rows = (
                    (
                        await conn.execute(
                            select(
                                memory_relations.c.relation_type,
                                memory_relations.c.from_action_id,
                                memory_relations.c.to_action_id,
                            )
                            .where(
                                memory_relations.c.tenant_id == tenant_id,
                                memory_relations.c.from_action_id.in_(related_ids)
                                | memory_relations.c.to_action_id.in_(related_ids),
                            )
                            .order_by(
                                memory_relations.c.relation_type.asc(),
                                memory_relations.c.from_action_id.asc(),
                                memory_relations.c.to_action_id.asc(),
                                memory_relations.c.id.asc(),
                            )
                        )
                    )
                    .mappings()
                    .all()
                )

        by_action: dict[int, list[dict]] = {}
        for rel in relation_rows:
            edge_out = {
                "type": rel["relation_type"],
                "direction": "outgoing",
                "other_action_id": rel["to_action_id"],
            }
            edge_in = {
                "type": rel["relation_type"],
                "direction": "incoming",
                "other_action_id": rel["from_action_id"],
            }
            by_action.setdefault(rel["from_action_id"], []).append(edge_out)
            by_action.setdefault(rel["to_action_id"], []).append(edge_in)
        for edges in by_action.values():
            edges.sort(
                key=lambda edge: (
                    edge["type"],
                    edge["direction"],
                    edge["other_action_id"],
                )
            )

        def _item(row) -> dict:
            edges = by_action.get(row["id"], [])
            return {
                "action_id": row["id"],
                "text": row["action_text"],
                "provenance": row["provenance"],
                "agent_id": row["agent_id"],
                "created_at": _iso(row["created_at"]),
                "pinned": row["pinned_at"] is not None,
                "archived": row["archived_at"] is not None,
                "superseded": any(
                    edge["type"] == "supersedes" and edge["direction"] == "incoming"
                    for edge in edges
                ),
                "contradicted": any(edge["type"] == "contradicts" for edge in edges),
                "relations": edges,
            }

        page = _topic_summary(topic)
        page["gist"] = _item(gist_row) if gist_row is not None else None
        if page["gist"] is not None:
            page["gist"]["revision"] = topic["gist_revision"]
        page["versions"] = [
            {
                "revision": version["revision"],
                "action_id": version["gist_action_id"],
                "text": version["gist_text"],
                "created_by_agent": version["created_by_agent"],
                "created_at": _iso(version["created_at"]),
                "superseded_at": _iso(version["superseded_at"]),
            }
            for version in versions
        ]
        page["evidence"] = [_item(row) for row in evidence_rows]
        return page

    async def set_topic_gist(
        self,
        tenant_id: str,
        namespace_id: str,
        slug: str,
        gist_text: str,
        expected_revision: int,
        agent_id: str,
        *,
        text_embedding: list[float] | None = None,
        origin: str = "manual",
        source_ids: list[int] | None = None,
        provenance: dict | None = None,
        salience: float = 0.5,
        claim_generation: int | None = None,
        enforce_protection: bool = False,
    ) -> dict:
        """Publish a new current gist if ``gist_revision`` is still expected.

        The new summary is its own actions row, pinned so dream and decay
        leave the page alone. The previous summary is unpinned and archived
        (still readable from ``versions``) and is not deleted. Attached
        source memories are not archived or deleted. A revision mismatch
        raises TopicError 409 and writes nothing.

        ``text_embedding`` is the precomputed gist-channel vector. Rows
        without one do not appear in text search. ``origin`` is ``manual``
        or ``dream``. When ``claim_generation`` is set, the write also
        requires that this worker still owns the topic rebuild lease. When
        ``enforce_protection`` is set, a pinned or manually published gist
        is left in place unless the topic opted in.
        """
        slug = validate_slug(slug)
        gist_text = validate_gist_text(gist_text)
        if type(expected_revision) is not int or expected_revision < 0:
            raise TopicError(
                "expected_revision must be a non-negative integer",
                status_code=422,
            )
        if origin not in ("manual", "dream"):
            raise TopicError("gist origin must be 'manual' or 'dream'", status_code=422)
        if claim_generation is not None and (
            type(claim_generation) is not int or claim_generation < 1
        ):
            raise TopicError(
                "claim_generation must be a positive integer", status_code=422
            )
        if text_embedding is not None and len(text_embedding) != EMBEDDING_DIMENSION:
            raise TopicError(
                f"text embedding must have {EMBEDDING_DIMENSION} dimensions",
                status_code=422,
            )
        if not 0.0 <= float(salience) <= 1.0:
            raise TopicError("salience must be between 0 and 1", status_code=422)
        payload = (
            provenance
            if provenance is not None
            else {
                "v": 1,
                "source_type": "derived",
                "source_id": f"wiki:{slug}",
                "verified": False,
            }
        )
        try:
            async with self._engine.begin() as conn:
                topic = (
                    (
                        await conn.execute(
                            select(topics)
                            .where(
                                topics.c.tenant_id == tenant_id,
                                topics.c.namespace_id == namespace_id,
                                topics.c.slug == slug,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                if topic is None:
                    raise TopicError("topic not found", status_code=404)
                if claim_generation is not None and (
                    topic["rebuild_state"] != "processing"
                    or topic["rebuild_generation"] != claim_generation
                ):
                    raise TopicError(
                        "rebuild claim lost",
                        status_code=409,
                        gist_revision=topic["gist_revision"],
                        code="claim_lost",
                    )
                if topic["gist_revision"] != expected_revision:
                    raise TopicError(
                        "gist revision conflict",
                        status_code=409,
                        gist_revision=topic["gist_revision"],
                        code="conflict",
                    )
                if enforce_protection and not dream_may_overwrite_gist(
                    gist_revision=topic["gist_revision"],
                    current_gist_id=topic["current_gist_id"],
                    pinned=topic["pinned_at"] is not None,
                    gist_origin=topic["gist_origin"],
                    allow_dream_overwrite=bool(topic["allow_dream_overwrite"]),
                ):
                    raise TopicError(
                        "gist is protected from dream overwrite",
                        status_code=409,
                        gist_revision=topic["gist_revision"],
                        code="protected",
                    )
                new_revision = expected_revision + 1
                action_values: dict[str, Any] = {
                    "tenant_id": tenant_id,
                    "agent_id": agent_id,
                    "action_text": gist_text,
                    "namespace_id": namespace_id,
                    "salience": float(salience),
                    "pinned_at": func.now(),
                    "provenance": payload,
                }
                if text_embedding is not None:
                    action_values["text_embedding"] = text_embedding
                gist_id = (
                    await conn.execute(
                        pg_insert(actions)
                        .values(**action_values)
                        .returning(actions.c.id)
                    )
                ).scalar_one()
                previous_id = topic["current_gist_id"]
                if previous_id is not None:
                    await conn.execute(
                        update(actions)
                        .where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id == previous_id,
                        )
                        .values(pinned_at=None, archived_at=func.now())
                    )
                    from ._postgres_receipts import _write_event

                    await _write_event(
                        conn,
                        tenant_id,
                        previous_id,
                        "archive",
                        actor_agent=agent_id,
                        reason="Replaced by a newer gist of this topic.",
                        related_memory_id=gist_id,
                    )
                    await _write_event(
                        conn,
                        tenant_id,
                        gist_id,
                        "supersede",
                        actor_agent=agent_id,
                        reason="Replaced an older gist of this topic.",
                        related_memory_id=previous_id,
                    )
                    await conn.execute(
                        update(topic_gist_versions)
                        .where(
                            topic_gist_versions.c.topic_id == topic["id"],
                            topic_gist_versions.c.superseded_at.is_(None),
                        )
                        .values(superseded_at=func.now())
                    )
                await conn.execute(
                    pg_insert(topic_gist_versions).values(
                        topic_id=topic["id"],
                        revision=new_revision,
                        gist_action_id=gist_id,
                        gist_text=gist_text,
                        created_by_agent=agent_id,
                    )
                )
                if source_ids:
                    derivation_rows = [
                        {
                            "tenant_id": tenant_id,
                            "derived_id": gist_id,
                            "source_id": source_id,
                            "kind": "topic_gist",
                        }
                        for source_id in dict.fromkeys(source_ids)
                        if source_id != gist_id
                    ]
                    if derivation_rows:
                        await conn.execute(
                            pg_insert(memory_derivations).values(derivation_rows)
                        )
                updated = await conn.execute(
                    update(topics)
                    .where(
                        topics.c.id == topic["id"],
                        topics.c.gist_revision == expected_revision,
                    )
                    .values(
                        current_gist_id=gist_id,
                        gist_revision=new_revision,
                        gist_origin=origin,
                        updated_at=func.now(),
                    )
                )
                if (updated.rowcount or 0) != 1:
                    raise TopicError(
                        "gist revision conflict",
                        status_code=409,
                        gist_revision=topic["gist_revision"],
                        code="conflict",
                    )
        except TopicError:
            raise
        page = await self.get_topic(tenant_id, namespace_id, slug)
        if page is None:
            raise TopicError("topic not found", status_code=404)
        return page

    async def list_current_gist_ids(
        self, tenant_id: str, namespace_id: str
    ) -> set[int]:
        """Action ids that are the current gist of a topic in this namespace.

        Archived revisions are not current, so they are not included.
        """
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(topics.c.current_gist_id).where(
                        topics.c.tenant_id == tenant_id,
                        topics.c.namespace_id == namespace_id,
                        topics.c.current_gist_id.is_not(None),
                    )
                )
            ).fetchall()
        return {row[0] for row in rows}

    async def claim_topic_rebuild(
        self,
        tenant_id: str,
        *,
        namespace_id: str | None = None,
        slug: str | None = None,
        include_idle: bool = False,
    ) -> dict | None:
        """Claim one topic rebuild, or None if no unlocked row matches.

        Pending rows are the queue. ``include_idle`` also claims an idle
        topic, which is how an explicit rebuild starts work that nobody
        has marked pending. ``FOR UPDATE SKIP LOCKED`` means a second
        worker skips a row the first worker has locked and gets None.
        The returned ``claim_generation`` is required to publish and to
        finish. Generation is never reset.
        """
        states = ("pending", "idle") if include_idle else ("pending",)
        if slug is not None:
            slug = validate_slug(slug)
        async with self._engine.begin() as conn:
            stmt = (
                select(topics)
                .where(
                    topics.c.tenant_id == tenant_id,
                    topics.c.rebuild_state.in_(states),
                )
                .order_by(topics.c.updated_at.asc(), topics.c.id.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if namespace_id is not None:
                stmt = stmt.where(topics.c.namespace_id == namespace_id)
            if slug is not None:
                stmt = stmt.where(topics.c.slug == slug)
            topic = (await conn.execute(stmt)).mappings().one_or_none()
            if topic is None:
                return None
            sources, contradictions, fingerprint = await _snapshot_sources(
                conn, tenant_id, topic
            )
            published = None
            if topic["current_gist_id"] is not None:
                stored = (
                    await conn.execute(
                        select(actions.c.provenance).where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id == topic["current_gist_id"],
                        )
                    )
                ).scalar_one_or_none()
                if isinstance(stored, dict):
                    published = stored.get("rebuild_fingerprint")
            generation = int(topic["rebuild_generation"]) + 1
            await conn.execute(
                update(topics)
                .where(topics.c.id == topic["id"])
                .values(
                    rebuild_state="processing",
                    rebuild_generation=generation,
                    rebuild_locked_at=func.now(),
                    rebuild_dirty=False,
                    rebuild_error=None,
                    rebuild_base_revision=topic["gist_revision"],
                    rebuild_source_fingerprint=fingerprint,
                )
            )
        return {
            "topic_id": topic["id"],
            "namespace_id": _ns(topic["namespace_id"]),
            "slug": topic["slug"],
            "claim_generation": generation,
            "gist_revision": int(topic["gist_revision"]),
            "current_gist_id": topic["current_gist_id"],
            "pinned": topic["pinned_at"] is not None,
            "allow_dream_overwrite": bool(topic["allow_dream_overwrite"]),
            "gist_origin": topic["gist_origin"],
            "fingerprint": fingerprint,
            "published_fingerprint": published,
            "sources": sources,
            "contradictions": contradictions,
        }

    async def finish_topic_rebuild(
        self,
        topic_id: int,
        *,
        claim_generation: int,
        error: str | None = None,
        requeue: bool = False,
    ) -> bool:
        """Finish only the caller's processing claim. False means it was lost.

        A dirty topic (a memory attached during the claim) or an explicit
        ``requeue`` goes back to pending. Otherwise the topic is idle.
        """
        if type(claim_generation) is not int or claim_generation < 1:
            raise ValueError("claim_generation must be a positive integer")
        if error is not None:
            error = error[:500]
        async with self._engine.begin() as conn:
            result = await conn.execute(
                text(
                    """
                    UPDATE topics SET
                      rebuild_state = CASE
                        WHEN (:requeue OR rebuild_dirty) THEN 'pending'
                        ELSE 'idle'
                      END,
                      rebuild_locked_at = NULL,
                      rebuild_error = :error,
                      rebuild_dirty = false,
                      rebuild_base_revision = NULL,
                      rebuild_source_fingerprint = NULL,
                      updated_at = now()
                    WHERE id = :topic_id
                      AND rebuild_state = 'processing'
                      AND rebuild_generation = :claim_generation
                    """
                ),
                {
                    "topic_id": topic_id,
                    "claim_generation": claim_generation,
                    "error": error,
                    "requeue": requeue,
                },
            )
        return (result.rowcount or 0) == 1

    async def recover_stuck_topic_rebuilds(
        self,
        tenant_id: str,
        *,
        older_than_seconds: float,
        namespace_id: str | None = None,
    ) -> int:
        """Return processing claims older than the lease to pending.

        Generation is left as-is, so the crashed worker's finish and publish
        no longer match. A NULL lock is treated as already stale.
        """
        async with self._engine.begin() as conn:
            result = await conn.execute(
                text(
                    """
                    UPDATE topics SET
                      rebuild_state = 'pending',
                      rebuild_locked_at = NULL
                    WHERE tenant_id = :tenant_id
                      AND rebuild_state = 'processing'
                      AND (
                        rebuild_locked_at IS NULL
                        OR rebuild_locked_at < now()
                           - (:secs * interval '1 second')
                      )
                      AND (
                        CAST(:namespace_id AS text) IS NULL
                        OR namespace_id = CAST(:namespace_id AS uuid)
                      )
                    """
                ),
                {
                    "tenant_id": tenant_id,
                    "secs": older_than_seconds,
                    "namespace_id": namespace_id,
                },
            )
        return result.rowcount or 0

    async def set_memory_pinned(
        self, tenant_id: str, action_id: int, pinned: bool
    ) -> bool:
        """Set or clear ``actions.pinned_at``. False when the row is missing."""
        async with self._engine.begin() as conn:
            result = await conn.execute(
                update(actions)
                .where(
                    actions.c.tenant_id == tenant_id,
                    actions.c.id == action_id,
                )
                .values(pinned_at=func.now() if pinned else None)
            )
        return (result.rowcount or 0) == 1

    async def describe_actions(
        self, tenant_id: str, action_ids: list[int]
    ) -> list[dict]:
        """Tenant-scoped id, agent, and namespace for the ids that exist."""
        if not action_ids:
            return []
        async with self._engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        select(
                            actions.c.id,
                            actions.c.agent_id,
                            actions.c.namespace_id,
                        )
                        .where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_(action_ids),
                        )
                        .order_by(actions.c.id.asc())
                    )
                )
                .mappings()
                .all()
            )
        return [
            {
                "id": row["id"],
                "agent_id": row["agent_id"],
                "namespace_id": _ns(row["namespace_id"]),
            }
            for row in rows
        ]

    async def add_relation(
        self,
        tenant_id: str,
        from_action_id: int,
        to_action_id: int,
        relation_type: str,
        agent_id: str,
        *,
        reason: str | None = None,
        actor_key_id: int | None = None,
    ) -> dict:
        """Record a typed edge. Idempotent. Both ends must be this tenant's
        and in the same scope (both private to the same shape of namespace,
        including both unset). Does not replace ``action_links``.
        """
        relation_type = validate_relation_type(relation_type)
        if from_action_id == to_action_id:
            raise TopicError("a relation needs two different memories", status_code=422)
        described = await self.describe_actions(
            tenant_id, [from_action_id, to_action_id]
        )
        found = {row["id"] for row in described}
        if found != {from_action_id, to_action_id}:
            raise TopicError("memory not found", status_code=404)
        namespaces = {row["namespace_id"] for row in described}
        if len(namespaces) != 1:
            raise TopicError(
                "both memories must belong to the same namespace scope",
                status_code=422,
            )
        async with self._engine.begin() as conn:
            inserted = (
                await conn.execute(
                    pg_insert(memory_relations)
                    .values(
                        tenant_id=tenant_id,
                        from_action_id=from_action_id,
                        to_action_id=to_action_id,
                        relation_type=relation_type,
                        created_by_agent=agent_id,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            "from_action_id",
                            "to_action_id",
                            "relation_type",
                        ]
                    )
                    .returning(memory_relations.c.id)
                )
            ).first()
            if inserted is not None and relation_type == "supersedes":
                from ._postgres_receipts import _write_event
                from .receipts import DEFAULT_SUPERSEDE_REASON, clean_reason

                note = clean_reason(reason, default=DEFAULT_SUPERSEDE_REASON)
                for memory_id, related in (
                    (from_action_id, to_action_id),
                    (to_action_id, from_action_id),
                ):
                    await _write_event(
                        conn,
                        tenant_id,
                        memory_id,
                        "supersede",
                        actor_agent=agent_id,
                        actor_key_id=actor_key_id,
                        reason=note,
                        related_memory_id=related,
                    )
        return {
            "created": inserted is not None,
            "relation_type": relation_type,
            "from_action_id": from_action_id,
            "to_action_id": to_action_id,
            "namespace_id": described[0]["namespace_id"],
            "agent_ids": sorted({row["agent_id"] for row in described}),
        }


def _topic_summary(row) -> dict:
    return {
        "topic_id": row["id"],
        "namespace_id": _ns(row["namespace_id"]),
        "slug": row["slug"],
        "title": row["title"],
        "pinned": row["pinned_at"] is not None,
        "gist_revision": row["gist_revision"],
        "current_gist_id": row["current_gist_id"],
        "gist_origin": row["gist_origin"],
        "allow_dream_overwrite": bool(row["allow_dream_overwrite"]),
        "rebuild_state": row["rebuild_state"],
        "rebuild_error": row["rebuild_error"],
        "created_by_agent": row["created_by_agent"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


async def _snapshot_sources(
    conn, tenant_id: str, topic
) -> tuple[list[dict], list[dict], str]:
    """Live, non-superseded sources, including pinned rows, plus contradictions.

    The current gist is not a source of itself. Archived rows and memories
    that some supersedes edge points at are omitted. Pinned memories stay.
    """
    superseded = select(memory_relations.c.to_action_id).where(
        memory_relations.c.tenant_id == tenant_id,
        memory_relations.c.relation_type == "supersedes",
    )
    stmt = (
        select(
            actions.c.id,
            actions.c.action_text,
            actions.c.pinned_at,
            actions.c.provenance,
            actions.c.salience,
        )
        .select_from(
            topic_memories.join(actions, actions.c.id == topic_memories.c.action_id)
        )
        .where(
            topic_memories.c.topic_id == topic["id"],
            actions.c.tenant_id == tenant_id,
            actions.c.archived_at.is_(None),
            actions.c.deleted_at.is_(None),
            actions.c.id.notin_(superseded),
        )
        .order_by(actions.c.id.asc())
    )
    if topic["current_gist_id"] is not None:
        stmt = stmt.where(actions.c.id != topic["current_gist_id"])
    rows = (await conn.execute(stmt)).mappings().all()
    sources = [
        {
            "action_id": row["id"],
            "text": row["action_text"],
            "pinned": row["pinned_at"] is not None,
            "provenance": row["provenance"],
            "salience": float(row["salience"]),
        }
        for row in rows
    ]
    ids = [source["action_id"] for source in sources]
    texts = {source["action_id"]: source["text"] for source in sources}
    contradictions: list[dict] = []
    pairs: list[tuple[int, int]] = []
    if ids:
        edges = (
            await conn.execute(
                select(
                    memory_relations.c.from_action_id,
                    memory_relations.c.to_action_id,
                ).where(
                    memory_relations.c.tenant_id == tenant_id,
                    memory_relations.c.relation_type == "contradicts",
                    memory_relations.c.from_action_id.in_(ids),
                    memory_relations.c.to_action_id.in_(ids),
                )
            )
        ).fetchall()
        for left_id, right_id in edges:
            pair = (left_id, right_id)
            if tuple(sorted(pair)) in {tuple(sorted(existing)) for existing in pairs}:
                continue
            pairs.append(pair)
            contradictions.append(
                {
                    "left_id": left_id,
                    "right_id": right_id,
                    "left_text": texts[left_id],
                    "right_text": texts[right_id],
                }
            )
    return sources, contradictions, rebuild_fingerprint(ids, pairs)
