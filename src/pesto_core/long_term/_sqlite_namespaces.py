"""Namespace lifecycle, grants, and access checks (SqliteMemoryStore mixin)."""

from __future__ import annotations

import uuid

from ._sqlite_util import iso, utc_now


class SqliteNamespaceOps:
    """Mixin: namespaces + agent grants. Expects ``_read`` / ``_write``."""

    async def _insert_namespace(
        self,
        conn,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
    ) -> dict:
        now = utc_now()
        await conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, created_at) VALUES (?, ?)",
            (tenant_id, now),
        )
        namespace_id = str(uuid.uuid4())
        await conn.execute(
            """
            INSERT INTO namespaces (
                namespace_id, tenant_id, name, read_policy, write_policy, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (namespace_id, tenant_id, name, read_policy, write_policy, now),
        )
        return {
            "namespace_id": namespace_id,
            "name": name,
            "read_policy": read_policy,
            "write_policy": write_policy,
            "created_at": iso(now),
        }

    async def create_namespace(
        self,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
    ) -> dict:
        async def _run(conn):
            return await self._insert_namespace(
                conn, tenant_id, name, read_policy, write_policy
            )

        return await self._write(_run)

    async def create_namespace_with_agents(
        self,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
        agents: list[str],
    ) -> dict:
        async def _run(conn):
            ns = await self._insert_namespace(
                conn, tenant_id, name, read_policy, write_policy
            )
            for agent_id in agents:
                await conn.execute(
                    """
                    INSERT INTO namespace_agent_grants (
                        namespace_id, agent_id, can_read, can_write
                    ) VALUES (?, ?, 1, 1)
                    """,
                    (ns["namespace_id"], agent_id),
                )
            return ns

        ns = await self._write(_run)
        ns["agents"] = [
            {"agent_id": a, "can_read": True, "can_write": True} for a in agents
        ]
        return ns

    async def grant_agent(
        self,
        namespace_id: str,
        agent_id: str,
        can_read: bool,
        can_write: bool,
    ) -> dict:
        async def _run(conn):
            await conn.execute(
                """
                INSERT INTO namespace_agent_grants (
                    namespace_id, agent_id, can_read, can_write
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(namespace_id, agent_id) DO UPDATE SET
                    can_read = excluded.can_read,
                    can_write = excluded.can_write
                """,
                (namespace_id, agent_id, int(can_read), int(can_write)),
            )

        await self._write(_run)
        return {
            "namespace_id": namespace_id,
            "agent_id": agent_id,
            "can_read": can_read,
            "can_write": can_write,
        }

    async def get_namespace(self, tenant_id: str, namespace_id: str) -> dict | None:
        async def _run(conn):
            row = await (
                await conn.execute(
                    """
                    SELECT namespace_id, name, read_policy, write_policy, created_at
                    FROM namespaces
                    WHERE namespace_id = ? AND tenant_id = ?
                    """,
                    (namespace_id, tenant_id),
                )
            ).fetchone()
            return row

        row = await self._read(_run)
        if row is None:
            return None
        return {
            "namespace_id": str(row["namespace_id"]),
            "name": row["name"],
            "read_policy": row["read_policy"],
            "write_policy": row["write_policy"],
            "created_at": iso(row["created_at"]),
        }

    async def get_namespace_access(
        self, tenant_id: str, namespace_id: str, agent_id: str
    ) -> dict | None:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT n.read_policy, n.write_policy, g.agent_id,
                           g.can_read, g.can_write
                    FROM namespaces n
                    LEFT JOIN namespace_agent_grants g
                      ON g.namespace_id = n.namespace_id AND g.agent_id = ?
                    WHERE n.namespace_id = ? AND n.tenant_id = ?
                    """,
                    (agent_id, namespace_id, tenant_id),
                )
            ).fetchone()

        row = await self._read(_run)
        if row is None:
            return None
        is_member = row["agent_id"] is not None
        return {
            "read_policy": row["read_policy"],
            "write_policy": row["write_policy"],
            "is_member": is_member,
            "can_read": bool(row["can_read"]) if is_member else False,
            "can_write": bool(row["can_write"]) if is_member else False,
        }

    async def list_namespaces(self, tenant_id: str) -> list[dict]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT n.namespace_id, n.name, n.read_policy, n.write_policy,
                           n.created_at, g.agent_id, g.can_read, g.can_write
                    FROM namespaces n
                    LEFT JOIN namespace_agent_grants g
                      ON g.namespace_id = n.namespace_id
                    WHERE n.tenant_id = ?
                    ORDER BY n.name, g.agent_id
                    """,
                    (tenant_id,),
                )
            ).fetchall()

        rows = await self._read(_run)
        result: dict[str, dict] = {}
        for row in rows:
            ns_id = str(row["namespace_id"])
            if ns_id not in result:
                result[ns_id] = {
                    "namespace_id": ns_id,
                    "name": row["name"],
                    "read_policy": row["read_policy"],
                    "write_policy": row["write_policy"],
                    "created_at": iso(row["created_at"]),
                    "agents": [],
                }
            if row["agent_id"] is not None:
                result[ns_id]["agents"].append(
                    {
                        "agent_id": row["agent_id"],
                        "can_read": bool(row["can_read"]),
                        "can_write": bool(row["can_write"]),
                    }
                )
        return list(result.values())

    async def list_namespace_agents(
        self, tenant_id: str, namespace_id: str
    ) -> list[dict]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT g.agent_id, g.can_read, g.can_write
                    FROM namespace_agent_grants g
                    JOIN namespaces n ON n.namespace_id = g.namespace_id
                    WHERE g.namespace_id = ? AND n.tenant_id = ?
                    """,
                    (namespace_id, tenant_id),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [
            {
                "agent_id": r["agent_id"],
                "can_read": bool(r["can_read"]),
                "can_write": bool(r["can_write"]),
            }
            for r in rows
        ]

    async def remove_namespace_agent(
        self, tenant_id: str, namespace_id: str, agent_id: str
    ) -> bool:
        async def _run(conn):
            cur = await conn.execute(
                """
                DELETE FROM namespace_agent_grants
                WHERE namespace_id = ? AND agent_id = ?
                  AND namespace_id IN (
                    SELECT namespace_id FROM namespaces
                    WHERE namespace_id = ? AND tenant_id = ?
                  )
                """,
                (namespace_id, agent_id, namespace_id, tenant_id),
            )
            return cur.rowcount > 0

        return await self._write(_run)

    async def list_grant_agent_ids(self, tenant_id: str) -> list[str]:
        async def _run(conn):
            return await (
                await conn.execute(
                    """
                    SELECT DISTINCT g.agent_id
                    FROM namespace_agent_grants g
                    JOIN namespaces n ON n.namespace_id = g.namespace_id
                    WHERE n.tenant_id = ?
                    """,
                    (tenant_id,),
                )
            ).fetchall()

        rows = await self._read(_run)
        return [row["agent_id"] for row in rows if row["agent_id"]]

    async def remove_agent_grants(self, tenant_id: str, agent_id: str) -> int:
        async def _run(conn):
            cur = await conn.execute(
                """
                DELETE FROM namespace_agent_grants
                WHERE agent_id = ?
                  AND namespace_id IN (
                    SELECT namespace_id FROM namespaces WHERE tenant_id = ?
                  )
                """,
                (agent_id, tenant_id),
            )
            return cur.rowcount

        return await self._write(_run)

    async def delete_namespace(self, tenant_id: str, namespace_id: str) -> bool:
        async def _run(conn):
            cur = await conn.execute(
                """
                DELETE FROM namespaces
                WHERE namespace_id = ? AND tenant_id = ?
                """,
                (namespace_id, tenant_id),
            )
            return cur.rowcount > 0

        return await self._write(_run)
