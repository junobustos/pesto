"""Receipt reads and the undo / purge writes (SqliteMemoryStore mixin)."""

from __future__ import annotations

from typing import Any

from ._sqlite_util import iso, utc_now
from .receipts import UNDO_SUPERSEDE_RULE, clean_reason


def _ns(value) -> str | None:
    if value is None:
        return None
    return str(value)


class SqliteReceiptOps:
    """Mixin: receipt trail."""

    async def record_memory_event(
        self,
        tenant_id: str,
        memory_id: int,
        event_type: str,
        *,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
        session_id: str | None = None,
        source: str | None = None,
        reason: str | None = None,
        related_memory_id: int | None = None,
        text_snapshot: str | None = None,
    ) -> None:
        async def _run(conn):
            await _write_event(
                conn,
                tenant_id,
                memory_id,
                event_type,
                actor_agent=actor_agent,
                actor_key_id=actor_key_id,
                session_id=session_id,
                source=source,
                reason=reason,
                related_memory_id=related_memory_id,
                text_snapshot=text_snapshot,
            )

        await self._write(_run)

    async def get_memory_receipt(self, tenant_id: str, memory_id: int) -> dict | None:
        async def _run(conn):
            action = await (
                await conn.execute(
                    """
                    SELECT id, action_text, agent_id, namespace_id, created_at,
                           archived_at, deleted_at
                    FROM actions
                    WHERE tenant_id = ? AND id = ?
                    """,
                    (tenant_id, memory_id),
                )
            ).fetchone()
            events = await (
                await conn.execute(
                    """
                    SELECT * FROM memory_events
                    WHERE tenant_id = ? AND memory_id = ?
                    ORDER BY id ASC
                    """,
                    (tenant_id, memory_id),
                )
            ).fetchall()
            if action is None and not events:
                return None
            add_row = await (
                await conn.execute(
                    """
                    SELECT * FROM add_events
                    WHERE tenant_id = ? AND action_id = ?
                    ORDER BY id ASC LIMIT 1
                    """,
                    (tenant_id, memory_id),
                )
            ).fetchone()
            relations = await (
                await conn.execute(
                    """
                    SELECT from_action_id, to_action_id, created_by_agent, created_at
                    FROM memory_relations
                    WHERE tenant_id = ? AND relation_type = 'supersedes'
                      AND (from_action_id = ? OR to_action_id = ?)
                    """,
                    (tenant_id, memory_id, memory_id),
                )
            ).fetchall()
            other_ids = []
            for edge in relations:
                other = (
                    edge["to_action_id"]
                    if edge["from_action_id"] == memory_id
                    else edge["from_action_id"]
                )
                other_ids.append(other)
            texts: dict[int, str] = {}
            if other_ids:
                placeholders = ",".join("?" for _ in other_ids)
                rows = await (
                    await conn.execute(
                        f"""
                        SELECT id, action_text FROM actions
                        WHERE tenant_id = ? AND id IN ({placeholders})
                        """,
                        (tenant_id, *other_ids),
                    )
                ).fetchall()
                texts = {row["id"]: row["action_text"] for row in rows}
            key_id = _writer_key(events, add_row)
            label = None
            if key_id is not None:
                label_row = await (
                    await conn.execute(
                        "SELECT label FROM api_keys WHERE id = ? AND tenant_id = ?",
                        (key_id, tenant_id),
                    )
                ).fetchone()
                label = label_row["label"] if label_row else None
            return action, events, add_row, relations, texts, key_id, label

        packed = await self._read(_run)
        if packed is None:
            return None
        action, events, add_row, relations, texts, key_id, label = packed
        event_dicts = [_event_dict(row) for row in events]
        add_event = next((item for item in event_dicts if item["type"] == "add"), None)
        purged = action is None
        text = None
        if not purged:
            if action is not None:
                text = action["action_text"]
            elif add_event and add_event["text"]:
                text = add_event["text"]
            else:
                for item in reversed(event_dicts):
                    if item["text"]:
                        text = item["text"]
                        break
        else:
            for item in event_dicts:
                item["text"] = None
        agent_id = None
        namespace_id = None
        created_at = None
        if action is not None:
            agent_id = action["agent_id"]
            namespace_id = _ns(action["namespace_id"])
            created_at = iso(action["created_at"])
        elif events:
            agent_id = events[0]["memory_agent_id"]
            namespace_id = _ns(events[0]["namespace_id"])
            created_at = iso(events[0]["created_at"])
        session_id = None
        source = None
        if add_event is not None:
            session_id = add_event["session_id"]
            source = add_event["source"]
            if add_event["actor_agent"]:
                agent_id = agent_id or add_event["actor_agent"]
        elif add_row is not None:
            session_id = add_row["session_id"]
            source = add_row["source"]
            agent_id = agent_id or add_row["agent_id"]
            created_at = created_at or iso(add_row["created_at"])
        replaces = []
        replaced_by = []
        for edge in relations:
            if edge["from_action_id"] == memory_id:
                other = edge["to_action_id"]
                bucket = replaces
            else:
                other = edge["from_action_id"]
                bucket = replaced_by
            bucket.append(
                {
                    "id": other,
                    "text": None if purged else texts.get(other),
                    "actor_agent": edge["created_by_agent"],
                    "at": iso(edge["created_at"]),
                    "reason": _reason_for(event_dicts, other),
                }
            )
        return {
            "id": memory_id,
            "text": text,
            "agent_id": agent_id,
            "api_key_id": key_id,
            "api_key_label": label,
            "namespace_id": namespace_id,
            "session_id": session_id,
            "source": source,
            "created_at": created_at,
            "archived_at": iso(action["archived_at"]) if action else None,
            "deleted_at": iso(action["deleted_at"]) if action else None,
            "purged": purged,
            "replaces": replaces,
            "replaced_by": replaced_by,
            "events": event_dicts,
            "undo_supersede": UNDO_SUPERSEDE_RULE,
        }

    async def restore_memory(
        self,
        tenant_id: str,
        memory_id: int,
        *,
        reason: str | None = None,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
    ) -> bool:
        reason = clean_reason(reason, default="Restored an archived memory.")

        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    UPDATE actions SET archived_at = NULL
                    WHERE tenant_id = ? AND id = ? AND archived_at IS NOT NULL
                    RETURNING id, action_text, agent_id, namespace_id
                    """,
                    (tenant_id, memory_id),
                )
            ).fetchone()
            if row is None:
                return False
            await _insert_known(
                conn,
                tenant_id,
                memory_id,
                "restore",
                actor_agent=actor_agent,
                actor_key_id=actor_key_id,
                reason=reason,
                text_snapshot=row["action_text"],
                memory_agent_id=row["agent_id"],
                namespace_id=row["namespace_id"],
            )
            return True

        return await self._write(_run)

    async def undelete_memory(
        self,
        tenant_id: str,
        memory_id: int,
        *,
        reason: str | None = None,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
    ) -> bool:
        reason = clean_reason(reason, default="Restored a deleted memory.")

        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    UPDATE actions SET deleted_at = NULL
                    WHERE tenant_id = ? AND id = ? AND deleted_at IS NOT NULL
                    RETURNING id, action_text, agent_id, namespace_id
                    """,
                    (tenant_id, memory_id),
                )
            ).fetchone()
            if row is None:
                return False
            await _insert_known(
                conn,
                tenant_id,
                memory_id,
                "undelete",
                actor_agent=actor_agent,
                actor_key_id=actor_key_id,
                reason=reason,
                text_snapshot=row["action_text"],
                memory_agent_id=row["agent_id"],
                namespace_id=row["namespace_id"],
            )
            return True

        return await self._write(_run)

    async def undo_supersede(
        self,
        tenant_id: str,
        newer_id: int,
        older_id: int,
        *,
        reason: str | None = None,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
    ) -> dict | None:
        if newer_id == older_id:
            return None
        reason = clean_reason(
            reason,
            default=f"Reversed a replacement. {UNDO_SUPERSEDE_RULE}",
        )

        async def _run(conn):
            rows = await (
                await conn.execute(
                    """
                    SELECT id, action_text, agent_id, namespace_id, archived_at
                    FROM actions
                    WHERE tenant_id = ? AND id IN (?, ?)
                    """,
                    (tenant_id, newer_id, older_id),
                )
            ).fetchall()
            found = {row["id"]: row for row in rows}
            if set(found) != {newer_id, older_id}:
                return None
            removed = await (
                await conn.execute(
                    """
                    DELETE FROM memory_relations
                    WHERE tenant_id = ? AND from_action_id = ? AND to_action_id = ?
                      AND relation_type = 'supersedes'
                    RETURNING id
                    """,
                    (tenant_id, newer_id, older_id),
                )
            ).fetchone()
            if removed is None:
                return None
            older = found[older_id]
            restored = older["archived_at"] is not None
            if restored:
                await conn.execute(
                    """
                    UPDATE actions SET archived_at = NULL
                    WHERE tenant_id = ? AND id = ?
                    """,
                    (tenant_id, older_id),
                )
            for memory_id, related, row in (
                (newer_id, older_id, found[newer_id]),
                (older_id, newer_id, older),
            ):
                await _insert_known(
                    conn,
                    tenant_id,
                    memory_id,
                    "undo_supersede",
                    actor_agent=actor_agent,
                    actor_key_id=actor_key_id,
                    reason=reason,
                    related_memory_id=related,
                    text_snapshot=row["action_text"],
                    memory_agent_id=row["agent_id"],
                    namespace_id=row["namespace_id"],
                )
            return {
                "newer_id": newer_id,
                "older_id": older_id,
                "older_restored": restored,
                "newer_kept": True,
            }

        return await self._write(_run)

    async def purge_memory(
        self,
        tenant_id: str,
        memory_id: int,
        *,
        agent_id: str | None = None,
        reason: str | None = None,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
    ) -> bool:
        from ._sqlite_util import protected_sql

        reason = clean_reason(reason, default="Purged.")

        async def _run(conn):
            sql = f"""
                SELECT id, action_text, agent_id, namespace_id
                FROM actions
                WHERE tenant_id = ? AND id = ?
                  AND NOT {protected_sql("actions")}
            """
            params: list[Any] = [tenant_id, memory_id, tenant_id]
            if agent_id is not None:
                sql += " AND agent_id = ?"
                params.append(agent_id)
            row = await (await conn.execute(sql, params)).fetchone()
            if row is None:
                return False
            version = await (
                await conn.execute(
                    "SELECT id FROM topic_gist_versions WHERE gist_action_id = ?",
                    (memory_id,),
                )
            ).fetchone()
            if version is not None:
                return False
            await _insert_known(
                conn,
                tenant_id,
                memory_id,
                "purge",
                actor_agent=actor_agent,
                actor_key_id=actor_key_id,
                reason=reason,
                text_snapshot=None,
                memory_agent_id=row["agent_id"],
                namespace_id=row["namespace_id"],
            )
            await scrub_memory_text(conn, tenant_id, [memory_id])
            delete_sql = "DELETE FROM actions WHERE tenant_id = ? AND id = ?"
            delete_params: list[Any] = [tenant_id, memory_id]
            if agent_id is not None:
                delete_sql += " AND agent_id = ?"
                delete_params.append(agent_id)
            cur = await conn.execute(delete_sql, delete_params)
            return cur.rowcount > 0

        try:
            return await self._write(_run)
        except Exception:
            return False


async def _write_event(
    conn,
    tenant_id: str,
    memory_id: int,
    event_type: str,
    *,
    actor_agent: str | None = None,
    actor_key_id: int | None = None,
    session_id: str | None = None,
    source: str | None = None,
    reason: str | None = None,
    related_memory_id: int | None = None,
    text_snapshot: str | None = None,
    memory_agent_id: str | None = None,
    namespace_id: str | None = None,
) -> None:
    if text_snapshot is None or memory_agent_id is None or namespace_id is None:
        row = await (
            await conn.execute(
                """
                SELECT action_text, agent_id, namespace_id
                FROM actions WHERE tenant_id = ? AND id = ?
                """,
                (tenant_id, memory_id),
            )
        ).fetchone()
        if row is not None:
            if text_snapshot is None:
                text_snapshot = row["action_text"]
            if memory_agent_id is None:
                memory_agent_id = row["agent_id"]
            if namespace_id is None:
                namespace_id = row["namespace_id"]
    await _insert_known(
        conn,
        tenant_id,
        memory_id,
        event_type,
        actor_agent=actor_agent,
        actor_key_id=actor_key_id,
        session_id=session_id,
        source=source,
        reason=reason,
        related_memory_id=related_memory_id,
        text_snapshot=text_snapshot,
        memory_agent_id=memory_agent_id,
        namespace_id=namespace_id,
    )


async def _insert_known(
    conn,
    tenant_id: str,
    memory_id: int,
    event_type: str,
    *,
    actor_agent: str | None,
    actor_key_id: int | None,
    reason: str | None,
    text_snapshot: str | None,
    memory_agent_id: str | None,
    namespace_id: str | None,
    session_id: str | None = None,
    source: str | None = None,
    related_memory_id: int | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO memory_events (
            tenant_id, memory_id, action_id, event_type, actor_agent, actor_key_id,
            session_id, source, reason, related_memory_id, text_snapshot,
            memory_agent_id, namespace_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tenant_id,
            memory_id,
            memory_id,
            event_type,
            actor_agent,
            actor_key_id,
            session_id,
            source,
            reason,
            related_memory_id,
            text_snapshot,
            memory_agent_id,
            namespace_id,
            utc_now(),
        ),
    )


async def scrub_memory_text(conn, tenant_id: str, memory_ids: list[int]) -> None:
    if not memory_ids:
        return
    placeholders = ",".join("?" for _ in memory_ids)
    await conn.execute(
        f"""
        UPDATE memory_events SET text_snapshot = NULL
        WHERE tenant_id = ? AND memory_id IN ({placeholders})
        """,
        (tenant_id, *memory_ids),
    )


def _event_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "type": row["event_type"],
        "at": iso(row["created_at"]),
        "actor_agent": row["actor_agent"],
        "actor_key_id": row["actor_key_id"],
        "session_id": row["session_id"],
        "source": row["source"],
        "reason": row["reason"],
        "related_memory_id": row["related_memory_id"],
        "text": row["text_snapshot"],
    }


def _writer_key(events, add_row) -> int | None:
    for row in events:
        if row["event_type"] == "add" and row["actor_key_id"] is not None:
            return row["actor_key_id"]
    if add_row is not None and add_row["api_key_id"] is not None:
        return add_row["api_key_id"]
    return None


def _reason_for(events: list[dict], other_id: int) -> str | None:
    found = None
    for event in events:
        if event["related_memory_id"] != other_id:
            continue
        if event["type"] not in {"supersede", "archive", "merge"}:
            continue
        if event["reason"]:
            found = event["reason"]
    return found
