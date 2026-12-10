"""Receipt reads and the undo / purge writes (PostgresMemoryStore mixin)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from .pins import action_is_protected
from .receipts import UNDO_SUPERSEDE_RULE, clean_reason
from .schema import (
    actions,
    add_events,
    api_keys,
    memory_events,
    memory_relations,
    topic_gist_versions,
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


class PostgresReceiptOps:
    """Mixin: receipt trail. Expects ``self._engine``."""

    _engine: "AsyncEngine"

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
        """Append one receipt row. Fills text and scope from the action when omitted."""
        async with self._engine.begin() as conn:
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

    async def get_memory_receipt(self, tenant_id: str, memory_id: int) -> dict | None:
        """One document for who wrote a memory, what it replaced, and why.

        Includes soft-deleted rows. After a purge the action row is gone and
        the document is built from the trail. None when this tenant has
        neither the row nor any event for the id.
        """
        async with self._engine.connect() as conn:
            action = (
                (
                    await conn.execute(
                        select(
                            actions.c.id,
                            actions.c.action_text,
                            actions.c.agent_id,
                            actions.c.namespace_id,
                            actions.c.created_at,
                            actions.c.archived_at,
                            actions.c.deleted_at,
                        ).where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id == memory_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            events = (
                (
                    await conn.execute(
                        select(memory_events)
                        .where(
                            memory_events.c.tenant_id == tenant_id,
                            memory_events.c.memory_id == memory_id,
                        )
                        .order_by(memory_events.c.id.asc())
                    )
                )
                .mappings()
                .all()
            )
            if action is None and not events:
                return None
            add_row = (
                (
                    await conn.execute(
                        select(add_events)
                        .where(
                            add_events.c.tenant_id == tenant_id,
                            add_events.c.action_id == memory_id,
                        )
                        .order_by(add_events.c.id.asc())
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            relations = (
                (
                    await conn.execute(
                        select(
                            memory_relations.c.from_action_id,
                            memory_relations.c.to_action_id,
                            memory_relations.c.created_by_agent,
                            memory_relations.c.created_at,
                        ).where(
                            memory_relations.c.tenant_id == tenant_id,
                            memory_relations.c.relation_type == "supersedes",
                            (
                                (memory_relations.c.from_action_id == memory_id)
                                | (memory_relations.c.to_action_id == memory_id)
                            ),
                        )
                    )
                )
                .mappings()
                .all()
            )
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
                rows = (
                    await conn.execute(
                        select(actions.c.id, actions.c.action_text).where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_(other_ids),
                        )
                    )
                ).fetchall()
                texts = {row[0]: row[1] for row in rows}
            key_id = _writer_key(events, add_row)
            label = None
            if key_id is not None:
                label = (
                    await conn.execute(
                        select(api_keys.c.label).where(
                            api_keys.c.id == key_id,
                            api_keys.c.tenant_id == tenant_id,
                        )
                    )
                ).scalar()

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
            created_at = _iso(action["created_at"])
        elif events:
            agent_id = events[0]["memory_agent_id"]
            namespace_id = _ns(events[0]["namespace_id"])
            created_at = _iso(events[0]["created_at"])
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
            created_at = created_at or _iso(add_row["created_at"])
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
                    "at": _iso(edge["created_at"]),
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
            "archived_at": _iso(action["archived_at"]) if action else None,
            "deleted_at": _iso(action["deleted_at"]) if action else None,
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
        """Clear archived_at. Does not undelete. Records a restore event."""
        reason = clean_reason(reason, default="Restored an archived memory.")
        async with self._engine.begin() as conn:
            row = (
                await conn.execute(
                    update(actions)
                    .where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id == memory_id,
                        actions.c.archived_at.is_not(None),
                    )
                    .values(archived_at=None)
                    .returning(
                        actions.c.id,
                        actions.c.action_text,
                        actions.c.agent_id,
                        actions.c.namespace_id,
                    )
                )
            ).first()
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
                text_snapshot=row[1],
                memory_agent_id=row[2],
                namespace_id=row[3],
            )
        return True

    async def undelete_memory(
        self,
        tenant_id: str,
        memory_id: int,
        *,
        reason: str | None = None,
        actor_agent: str | None = None,
        actor_key_id: int | None = None,
    ) -> bool:
        """Clear deleted_at. Does not un-archive. Records an undelete event."""
        reason = clean_reason(reason, default="Restored a deleted memory.")
        async with self._engine.begin() as conn:
            row = (
                await conn.execute(
                    update(actions)
                    .where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id == memory_id,
                        actions.c.deleted_at.is_not(None),
                    )
                    .values(deleted_at=None)
                    .returning(
                        actions.c.id,
                        actions.c.action_text,
                        actions.c.agent_id,
                        actions.c.namespace_id,
                    )
                )
            ).first()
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
                text_snapshot=row[1],
                memory_agent_id=row[2],
                namespace_id=row[3],
            )
        return True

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
        """Drop the supersedes edge and make the older memory active again.

        The newer memory stays as it is. None when either row is missing or
        there is no supersedes edge from newer to older.
        """
        if newer_id == older_id:
            return None
        reason = clean_reason(
            reason,
            default=f"Reversed a replacement. {UNDO_SUPERSEDE_RULE}",
        )
        async with self._engine.begin() as conn:
            rows = (
                (
                    await conn.execute(
                        select(
                            actions.c.id,
                            actions.c.action_text,
                            actions.c.agent_id,
                            actions.c.namespace_id,
                            actions.c.archived_at,
                        ).where(
                            actions.c.tenant_id == tenant_id,
                            actions.c.id.in_([newer_id, older_id]),
                        )
                    )
                )
                .mappings()
                .all()
            )
            found = {row["id"]: row for row in rows}
            if set(found) != {newer_id, older_id}:
                return None
            removed = (
                await conn.execute(
                    delete(memory_relations)
                    .where(
                        memory_relations.c.tenant_id == tenant_id,
                        memory_relations.c.from_action_id == newer_id,
                        memory_relations.c.to_action_id == older_id,
                        memory_relations.c.relation_type == "supersedes",
                    )
                    .returning(memory_relations.c.id)
                )
            ).first()
            if removed is None:
                return None
            older = found[older_id]
            restored = older["archived_at"] is not None
            if restored:
                await conn.execute(
                    update(actions)
                    .where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id == older_id,
                    )
                    .values(archived_at=None)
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
        """Hard-delete one memory after writing a purge event.

        Pinned rows and gist versions are kept. ``agent_id`` set limits the
        delete to that agent's rows. A miss and a protected row return False.
        """
        reason = clean_reason(reason, default="Purged.")
        owned = [actions.c.tenant_id == tenant_id, actions.c.id == memory_id]
        if agent_id is not None:
            owned.append(actions.c.agent_id == agent_id)
        try:
            async with self._engine.begin() as conn:
                row = (
                    (
                        await conn.execute(
                            select(
                                actions.c.id,
                                actions.c.action_text,
                                actions.c.agent_id,
                                actions.c.namespace_id,
                            ).where(*owned, ~action_is_protected(actions, tenant_id))
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    return False
                version = (
                    await conn.execute(
                        select(topic_gist_versions.c.id).where(
                            topic_gist_versions.c.gist_action_id == memory_id
                        )
                    )
                ).first()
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
                result = await conn.execute(delete(actions).where(*owned))
            return result.rowcount > 0
        except IntegrityError:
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
        row = (
            (
                await conn.execute(
                    select(
                        actions.c.action_text,
                        actions.c.agent_id,
                        actions.c.namespace_id,
                    ).where(
                        actions.c.tenant_id == tenant_id,
                        actions.c.id == memory_id,
                    )
                )
            )
            .mappings()
            .first()
        )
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
        insert(memory_events).values(
            tenant_id=tenant_id,
            memory_id=memory_id,
            action_id=memory_id,
            event_type=event_type,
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
    )


async def scrub_memory_text(conn, tenant_id: str, memory_ids: list[int]) -> None:
    """Drop stored memory text from the receipt trail for these ids.

    Reasons, actors, and timestamps stay. Used when a memory is purged or
    wiped by a privacy delete, so the original words are not recoverable.
    """
    if not memory_ids:
        return
    await conn.execute(
        update(memory_events)
        .where(
            memory_events.c.tenant_id == tenant_id,
            memory_events.c.memory_id.in_(memory_ids),
        )
        .values(text_snapshot=None)
    )


def _event_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "type": row["event_type"],
        "at": _iso(row["created_at"]),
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


__all__ = ["PostgresReceiptOps", "_write_event"]
