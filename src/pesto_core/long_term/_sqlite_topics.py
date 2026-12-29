"""Topic, gist, pin, and typed-relation queries (SqliteMemoryStore mixin)."""

from __future__ import annotations

from typing import Any

from ._sqlite_util import dump_json, iso, load_json, pack_embedding, utc_now
from .schema import EMBEDDING_DIMENSION
from .topics import (
    TopicError,
    dream_may_overwrite_gist,
    rebuild_fingerprint,
    validate_gist_text,
    validate_relation_type,
    validate_slug,
    validate_title,
)


def _ns(value) -> str | None:
    if value is None:
        return None
    return str(value)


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
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
    }


class SqliteTopicOps:
    """Mixin: topics and typed relations."""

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
        slug = validate_slug(slug)
        title = validate_title(title)
        now = utc_now()

        async def _run(conn):
            try:
                cur = await conn.execute(
                    """
                    INSERT INTO topics (
                        tenant_id, namespace_id, slug, title, pinned_at,
                        allow_dream_overwrite, created_by_agent, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING *
                    """,
                    (
                        tenant_id,
                        namespace_id,
                        slug,
                        title,
                        now if pinned else None,
                        int(bool(allow_dream_overwrite)),
                        agent_id,
                        now,
                        now,
                    ),
                )
                return await cur.fetchone()
            except Exception as exc:
                raise TopicError(
                    f"a topic with slug '{slug}' already exists in this namespace",
                    status_code=409,
                ) from exc

        row = await self._write(_run)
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
        slug = validate_slug(slug)
        sets = ["updated_at = ?"]
        params: list[Any] = [utc_now()]
        if new_slug is not None:
            sets.append("slug = ?")
            params.append(validate_slug(new_slug))
        if update_title:
            sets.append("title = ?")
            params.append(validate_title(title))
        if update_allow_dream_overwrite:
            sets.append("allow_dream_overwrite = ?")
            params.append(int(bool(allow_dream_overwrite)))
        if len(sets) == 1:
            raise TopicError("nothing to update", status_code=422)

        async def _run(conn):
            try:
                cur = await conn.execute(
                    f"""
                    UPDATE topics SET {", ".join(sets)}
                    WHERE tenant_id = ? AND namespace_id = ? AND slug = ?
                    RETURNING *
                    """,
                    (*params, tenant_id, namespace_id, slug),
                )
                return await cur.fetchone()
            except Exception as exc:
                raise TopicError(
                    "a topic with that slug already exists in this namespace",
                    status_code=409,
                ) from exc

        row = await self._write(_run)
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

        async def _run(conn):
            now = utc_now()
            cur = await conn.execute(
                """
                UPDATE topics SET pinned_at = ?, updated_at = ?
                WHERE tenant_id = ? AND namespace_id = ? AND slug = ?
                RETURNING *
                """,
                (now if pinned else None, now, tenant_id, namespace_id, slug),
            )
            return await cur.fetchone()

        row = await self._write(_run)
        if row is None:
            raise TopicError("topic not found", status_code=404)
        return _topic_summary(row)

    async def find_topic(
        self, tenant_id: str, namespace_id: str, slug: str
    ) -> dict | None:
        slug = validate_slug(slug)

        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT * FROM topics
                    WHERE tenant_id = ? AND namespace_id = ? AND slug = ?
                    """,
                    (tenant_id, namespace_id, slug),
                )
            ).fetchone()

        row = await self._read(_run)
        if row is None:
            return None
        return _topic_summary(row)

    async def list_topics(self, tenant_id: str, namespace_id: str) -> list[dict]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT * FROM topics
                    WHERE tenant_id = ? AND namespace_id = ?
                    ORDER BY slug ASC, id ASC
                    """,
                    (tenant_id, namespace_id),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [_topic_summary(row) for row in rows]

    async def get_topic(
        self, tenant_id: str, namespace_id: str, slug: str
    ) -> dict | None:
        slug = validate_slug(slug)

        async def _run(conn):
            topic = await (
                await conn.execute(
                    """
                    SELECT * FROM topics
                    WHERE tenant_id = ? AND namespace_id = ? AND slug = ?
                    """,
                    (tenant_id, namespace_id, slug),
                )
            ).fetchone()
            if topic is None:
                return None
            versions = await (
                await conn.execute(
                    """
                    SELECT * FROM topic_gist_versions
                    WHERE topic_id = ?
                    ORDER BY revision ASC, id ASC
                    """,
                    (topic["id"],),
                )
            ).fetchall()
            evidence_rows = await (
                await conn.execute(
                    """
                    SELECT a.id, a.action_text, a.provenance, a.agent_id,
                           a.created_at, a.pinned_at, a.archived_at
                    FROM topic_memories tm
                    JOIN actions a ON a.id = tm.action_id
                    WHERE tm.topic_id = ? AND a.tenant_id = ?
                    ORDER BY a.id ASC
                    """,
                    (topic["id"], tenant_id),
                )
            ).fetchall()
            gist_row = None
            if topic["current_gist_id"] is not None:
                gist_row = await (
                    await conn.execute(
                        """
                        SELECT id, action_text, provenance, agent_id, created_at,
                               pinned_at, archived_at
                        FROM actions WHERE tenant_id = ? AND id = ?
                        """,
                        (tenant_id, topic["current_gist_id"]),
                    )
                ).fetchone()
            related_ids = [row["id"] for row in evidence_rows]
            if gist_row is not None:
                related_ids.append(gist_row["id"])
            relation_rows = []
            if related_ids:
                placeholders = ",".join("?" for _ in related_ids)
                relation_rows = await (
                    await conn.execute(
                        f"""
                        SELECT relation_type, from_action_id, to_action_id
                        FROM memory_relations
                        WHERE tenant_id = ?
                          AND (from_action_id IN ({placeholders})
                               OR to_action_id IN ({placeholders}))
                        ORDER BY relation_type ASC, from_action_id ASC,
                                 to_action_id ASC, id ASC
                        """,
                        (tenant_id, *related_ids, *related_ids),
                    )
                ).fetchall()
            return topic, versions, evidence_rows, gist_row, relation_rows

        packed = await self._read(_run)
        if packed is None:
            return None
        topic, versions, evidence_rows, gist_row, relation_rows = packed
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
                "provenance": load_json(row["provenance"]),
                "agent_id": row["agent_id"],
                "created_at": iso(row["created_at"]),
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
                "created_at": iso(version["created_at"]),
                "superseded_at": iso(version["superseded_at"]),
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

        async def _run(conn):
            from ._sqlite_receipts import _write_event

            topic = await (
                await conn.execute(
                    """
                    SELECT * FROM topics
                    WHERE tenant_id = ? AND namespace_id = ? AND slug = ?
                    """,
                    (tenant_id, namespace_id, slug),
                )
            ).fetchone()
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
            now = utc_now()
            cur = await conn.execute(
                """
                INSERT INTO actions (
                    tenant_id, agent_id, action_text, namespace_id, salience,
                    pinned_at, provenance, text_embedding, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    tenant_id,
                    agent_id,
                    gist_text,
                    namespace_id,
                    float(salience),
                    now,
                    dump_json(payload),
                    pack_embedding(text_embedding),
                    now,
                ),
            )
            gist_id = (await cur.fetchone())[0]
            previous_id = topic["current_gist_id"]
            if previous_id is not None:
                await conn.execute(
                    """
                    UPDATE actions SET pinned_at = NULL, archived_at = ?
                    WHERE tenant_id = ? AND id = ?
                    """,
                    (now, tenant_id, previous_id),
                )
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
                    """
                    UPDATE topic_gist_versions SET superseded_at = ?
                    WHERE topic_id = ? AND superseded_at IS NULL
                    """,
                    (now, topic["id"]),
                )
            await conn.execute(
                """
                INSERT INTO topic_gist_versions (
                    topic_id, revision, gist_action_id, gist_text,
                    created_by_agent, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (topic["id"], new_revision, gist_id, gist_text, agent_id, now),
            )
            if source_ids:
                for source_id in dict.fromkeys(source_ids):
                    if source_id == gist_id:
                        continue
                    await conn.execute(
                        """
                        INSERT OR IGNORE INTO memory_derivations (
                            tenant_id, derived_id, source_id, kind, created_at
                        ) VALUES (?, ?, ?, 'topic_gist', ?)
                        """,
                        (tenant_id, gist_id, source_id, now),
                    )
            updated = await conn.execute(
                """
                UPDATE topics SET
                    current_gist_id = ?, gist_revision = ?, gist_origin = ?,
                    updated_at = ?
                WHERE id = ? AND gist_revision = ?
                """,
                (gist_id, new_revision, origin, now, topic["id"], expected_revision),
            )
            if (updated.rowcount or 0) != 1:
                raise TopicError(
                    "gist revision conflict",
                    status_code=409,
                    gist_revision=topic["gist_revision"],
                    code="conflict",
                )

        await self._write(_run)
        page = await self.get_topic(tenant_id, namespace_id, slug)
        if page is None:
            raise TopicError("topic not found", status_code=404)
        return page

    async def list_current_gist_ids(
        self, tenant_id: str, namespace_id: str
    ) -> set[int]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT current_gist_id FROM topics
                    WHERE tenant_id = ? AND namespace_id = ?
                      AND current_gist_id IS NOT NULL
                    """,
                    (tenant_id, namespace_id),
                )
            ).fetchall()

        rows = await self._read(_run)
        return {row[0] for row in rows}

    async def claim_topic_rebuild(
        self,
        tenant_id: str,
        *,
        namespace_id: str | None = None,
        slug: str | None = None,
        include_idle: bool = False,
    ) -> dict | None:
        states = ("pending", "idle") if include_idle else ("pending",)
        if slug is not None:
            slug = validate_slug(slug)

        async def _run(conn):
            sql = f"""
                SELECT * FROM topics
                WHERE tenant_id = ?
                  AND rebuild_state IN ({",".join("?" for _ in states)})
            """
            params: list[Any] = [tenant_id, *states]
            if namespace_id is not None:
                sql += " AND namespace_id = ?"
                params.append(namespace_id)
            if slug is not None:
                sql += " AND slug = ?"
                params.append(slug)
            sql += " ORDER BY updated_at ASC, id ASC LIMIT 1"
            topic = await (await conn.execute(sql, params)).fetchone()
            if topic is None:
                return None
            sources, contradictions, fingerprint = await _snapshot_sources(
                conn, tenant_id, topic
            )
            published = None
            if topic["current_gist_id"] is not None:
                stored = await (
                    await conn.execute(
                        "SELECT provenance FROM actions WHERE tenant_id = ? AND id = ?",
                        (tenant_id, topic["current_gist_id"]),
                    )
                ).fetchone()
                payload = load_json(stored["provenance"]) if stored else None
                if isinstance(payload, dict):
                    published = payload.get("rebuild_fingerprint")
            generation = int(topic["rebuild_generation"]) + 1
            now = utc_now()
            claimed = await conn.execute(
                """
                UPDATE topics SET
                    rebuild_state = 'processing',
                    rebuild_generation = ?,
                    rebuild_locked_at = ?,
                    rebuild_dirty = 0,
                    rebuild_error = NULL,
                    rebuild_base_revision = ?,
                    rebuild_source_fingerprint = ?
                WHERE id = ? AND rebuild_state IN ({states})
                """.replace("{states}", ",".join("?" for _ in states)),
                (
                    generation,
                    now,
                    topic["gist_revision"],
                    fingerprint,
                    topic["id"],
                    *states,
                ),
            )
            if (claimed.rowcount or 0) != 1:
                return None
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

        return await self._write(_run)

    async def finish_topic_rebuild(
        self,
        topic_id: int,
        *,
        claim_generation: int,
        error: str | None = None,
        requeue: bool = False,
    ) -> bool:
        if type(claim_generation) is not int or claim_generation < 1:
            raise ValueError("claim_generation must be a positive integer")
        if error is not None:
            error = error[:500]

        async def _run(conn):
            cur = await conn.execute(
                """
                UPDATE topics SET
                  rebuild_state = CASE
                    WHEN (? OR rebuild_dirty) THEN 'pending'
                    ELSE 'idle'
                  END,
                  rebuild_locked_at = NULL,
                  rebuild_error = ?,
                  rebuild_dirty = 0,
                  rebuild_base_revision = NULL,
                  rebuild_source_fingerprint = NULL,
                  updated_at = ?
                WHERE id = ?
                  AND rebuild_state = 'processing'
                  AND rebuild_generation = ?
                """,
                (int(requeue), error, utc_now(), topic_id, claim_generation),
            )
            return (cur.rowcount or 0) == 1

        return await self._write(_run)

    async def recover_stuck_topic_rebuilds(
        self,
        tenant_id: str,
        *,
        older_than_seconds: float,
        namespace_id: str | None = None,
    ) -> int:
        from datetime import UTC, datetime, timedelta

        cutoff = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).isoformat()

        async def _run(conn):
            sql = """
                UPDATE topics SET rebuild_state = 'pending', rebuild_locked_at = NULL
                WHERE tenant_id = ?
                  AND rebuild_state = 'processing'
                  AND (rebuild_locked_at IS NULL OR rebuild_locked_at < ?)
            """
            params: list[Any] = [tenant_id, cutoff]
            if namespace_id is not None:
                sql += " AND namespace_id = ?"
                params.append(namespace_id)
            cur = await conn.execute(sql, params)
            return cur.rowcount or 0

        return await self._write(_run)

    async def set_memory_pinned(
        self, tenant_id: str, action_id: int, pinned: bool
    ) -> bool:
        async def _run(conn):
            cur = await conn.execute(
                """
                UPDATE actions SET pinned_at = ?
                WHERE tenant_id = ? AND id = ?
                """,
                (utc_now() if pinned else None, tenant_id, action_id),
            )
            return (cur.rowcount or 0) == 1

        return await self._write(_run)

    async def describe_actions(
        self, tenant_id: str, action_ids: list[int]
    ) -> list[dict]:
        if not action_ids:
            return []
        placeholders = ",".join("?" for _ in action_ids)

        async def _run(conn):
            return await (
                await conn.execute(
                    f"""
                    SELECT id, agent_id, namespace_id FROM actions
                    WHERE tenant_id = ? AND id IN ({placeholders})
                    ORDER BY id ASC
                    """,
                    (tenant_id, *action_ids),
                )
            ).fetchall()

        rows = await self._read(_run)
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

        async def _run(conn):
            from ._sqlite_receipts import _write_event
            from .receipts import DEFAULT_SUPERSEDE_REASON, clean_reason

            cur = await conn.execute(
                """
                INSERT OR IGNORE INTO memory_relations (
                    tenant_id, from_action_id, to_action_id, relation_type,
                    created_by_agent, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    tenant_id,
                    from_action_id,
                    to_action_id,
                    relation_type,
                    agent_id,
                    utc_now(),
                ),
            )
            inserted = await cur.fetchone()
            if inserted is not None and relation_type == "supersedes":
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
            return inserted is not None

        created = await self._write(_run)
        return {
            "created": created,
            "relation_type": relation_type,
            "from_action_id": from_action_id,
            "to_action_id": to_action_id,
            "namespace_id": described[0]["namespace_id"],
            "agent_ids": sorted({row["agent_id"] for row in described}),
        }


async def _snapshot_sources(conn, tenant_id: str, topic):
    superseded_rows = await (
        await conn.execute(
            """
            SELECT to_action_id FROM memory_relations
            WHERE tenant_id = ? AND relation_type = 'supersedes'
            """,
            (tenant_id,),
        )
    ).fetchall()
    superseded = {row[0] for row in superseded_rows}
    sql = """
        SELECT a.id, a.action_text, a.pinned_at, a.provenance, a.salience
        FROM topic_memories tm
        JOIN actions a ON a.id = tm.action_id
        WHERE tm.topic_id = ? AND a.tenant_id = ?
          AND a.archived_at IS NULL AND a.deleted_at IS NULL
    """
    params: list[Any] = [topic["id"], tenant_id]
    if topic["current_gist_id"] is not None:
        sql += " AND a.id != ?"
        params.append(topic["current_gist_id"])
    sql += " ORDER BY a.id ASC"
    rows = await (await conn.execute(sql, params)).fetchall()
    sources = [
        {
            "action_id": row["id"],
            "text": row["action_text"],
            "pinned": row["pinned_at"] is not None,
            "provenance": load_json(row["provenance"]),
            "salience": float(row["salience"]),
        }
        for row in rows
        if row["id"] not in superseded
    ]
    ids = [source["action_id"] for source in sources]
    texts = {source["action_id"]: source["text"] for source in sources}
    contradictions: list[dict] = []
    pairs: list[tuple[int, int]] = []
    if ids:
        placeholders = ",".join("?" for _ in ids)
        edges = await (
            await conn.execute(
                f"""
                SELECT from_action_id, to_action_id FROM memory_relations
                WHERE tenant_id = ? AND relation_type = 'contradicts'
                  AND from_action_id IN ({placeholders})
                  AND to_action_id IN ({placeholders})
                """,
                (tenant_id, *ids, *ids),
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
