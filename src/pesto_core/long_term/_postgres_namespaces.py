"""Namespace lifecycle, grants, and access checks (PostgresMemoryStore mixin).

Implements the ``NamespaceStorage`` protocol. Every lookup is tenant-scoped:
another tenant's namespace UUID simply does not resolve.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .schema import namespace_agent_grants, namespaces, tenants

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


class PostgresNamespaceOps:
    """Mixin: namespaces + agent grants. Expects ``self._engine``."""

    _engine: "AsyncEngine"

    async def _insert_namespace(
        self,
        conn,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
    ) -> dict:
        await conn.execute(
            pg_insert(tenants)
            .values(tenant_id=tenant_id)
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )
        row = (
            await conn.execute(
                insert(namespaces)
                .values(
                    tenant_id=tenant_id,
                    name=name,
                    read_policy=read_policy,
                    write_policy=write_policy,
                )
                .returning(
                    namespaces.c.namespace_id,
                    namespaces.c.name,
                    namespaces.c.read_policy,
                    namespaces.c.write_policy,
                    namespaces.c.created_at,
                )
            )
        ).one()
        return {
            "namespace_id": str(row[0]),
            "name": row[1],
            "read_policy": row[2],
            "write_policy": row[3],
            "created_at": row[4].isoformat(),
        }

    async def create_namespace(
        self,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
    ) -> dict:
        async with self._engine.begin() as conn:
            return await self._insert_namespace(
                conn, tenant_id, name, read_policy, write_policy
            )

    async def create_namespace_with_agents(
        self,
        tenant_id: str,
        name: str,
        read_policy: str,
        write_policy: str,
        agents: list[str],
    ) -> dict:
        # Single transaction — namespace + all grants succeed together or roll back.
        async with self._engine.begin() as conn:
            ns = await self._insert_namespace(
                conn, tenant_id, name, read_policy, write_policy
            )
            if agents:
                await conn.execute(
                    insert(namespace_agent_grants),
                    [
                        {
                            "namespace_id": ns["namespace_id"],
                            "agent_id": a,
                            "can_read": True,
                            "can_write": True,
                        }
                        for a in agents
                    ],
                )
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
        async with self._engine.begin() as conn:
            await conn.execute(
                pg_insert(namespace_agent_grants)
                .values(
                    namespace_id=namespace_id,
                    agent_id=agent_id,
                    can_read=can_read,
                    can_write=can_write,
                )
                .on_conflict_do_update(
                    index_elements=["namespace_id", "agent_id"],
                    set_={"can_read": can_read, "can_write": can_write},
                )
            )
        return {
            "namespace_id": namespace_id,
            "agent_id": agent_id,
            "can_read": can_read,
            "can_write": can_write,
        }

    async def get_namespace(self, tenant_id: str, namespace_id: str) -> dict | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(
                        namespaces.c.namespace_id,
                        namespaces.c.name,
                        namespaces.c.read_policy,
                        namespaces.c.write_policy,
                        namespaces.c.created_at,
                    ).where(
                        namespaces.c.namespace_id == namespace_id,
                        namespaces.c.tenant_id == tenant_id,
                    )
                )
            ).first()
        if row is None:
            return None
        return {
            "namespace_id": str(row[0]),
            "name": row[1],
            "read_policy": row[2],
            "write_policy": row[3],
            "created_at": row[4].isoformat(),
        }

    async def get_namespace_access(
        self, tenant_id: str, namespace_id: str, agent_id: str
    ) -> dict | None:
        grants = namespace_agent_grants.alias("g")
        q = (
            select(
                namespaces.c.read_policy,
                namespaces.c.write_policy,
                grants.c.agent_id,
                grants.c.can_read,
                grants.c.can_write,
            )
            .select_from(
                namespaces.outerjoin(
                    grants,
                    (grants.c.namespace_id == namespaces.c.namespace_id)
                    & (grants.c.agent_id == agent_id),
                )
            )
            .where(
                namespaces.c.namespace_id == namespace_id,
                namespaces.c.tenant_id == tenant_id,
            )
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(q)).first()
        if row is None:
            return None
        is_member = row[2] is not None
        return {
            "read_policy": row[0],
            "write_policy": row[1],
            "is_member": is_member,
            "can_read": bool(row[3]) if is_member else False,
            "can_write": bool(row[4]) if is_member else False,
        }

    async def list_namespaces(self, tenant_id: str) -> list[dict]:
        # Single JOIN so we never do N+1 queries for agents.
        q = (
            select(
                namespaces.c.namespace_id,
                namespaces.c.name,
                namespaces.c.read_policy,
                namespaces.c.write_policy,
                namespaces.c.created_at,
                namespace_agent_grants.c.agent_id,
                namespace_agent_grants.c.can_read,
                namespace_agent_grants.c.can_write,
            )
            .select_from(
                namespaces.outerjoin(
                    namespace_agent_grants,
                    namespace_agent_grants.c.namespace_id == namespaces.c.namespace_id,
                )
            )
            .where(namespaces.c.tenant_id == tenant_id)
            .order_by(namespaces.c.name, namespace_agent_grants.c.agent_id)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(q)).fetchall()

        # Collapse rows into namespace dicts (multiple rows per namespace when
        # multiple agents are granted).
        result: dict[str, dict] = {}
        for row in rows:
            ns_id = str(row[0])
            if ns_id not in result:
                result[ns_id] = {
                    "namespace_id": ns_id,
                    "name": row[1],
                    "read_policy": row[2],
                    "write_policy": row[3],
                    "created_at": row[4].isoformat(),
                    "agents": [],
                }
            if row[5] is not None:  # agent_id (NULL when no grants yet)
                result[ns_id]["agents"].append(
                    {
                        "agent_id": row[5],
                        "can_read": row[6],
                        "can_write": row[7],
                    }
                )
        return list(result.values())

    async def list_namespace_agents(
        self, tenant_id: str, namespace_id: str
    ) -> list[dict]:
        # JOIN to namespaces so we only return rows when the namespace belongs
        # to this tenant — defense in depth in case a caller skips a precheck.
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(
                        namespace_agent_grants.c.agent_id,
                        namespace_agent_grants.c.can_read,
                        namespace_agent_grants.c.can_write,
                    )
                    .select_from(
                        namespace_agent_grants.join(
                            namespaces,
                            namespaces.c.namespace_id
                            == namespace_agent_grants.c.namespace_id,
                        )
                    )
                    .where(
                        namespace_agent_grants.c.namespace_id == namespace_id,
                        namespaces.c.tenant_id == tenant_id,
                    )
                )
            ).fetchall()
        return [{"agent_id": r[0], "can_read": r[1], "can_write": r[2]} for r in rows]

    async def remove_namespace_agent(
        self, tenant_id: str, namespace_id: str, agent_id: str
    ) -> bool:
        # Subquery enforces tenant scoping so a stray call cannot delete grants
        # from another tenant's namespace.
        ns_owned = select(namespaces.c.namespace_id).where(
            namespaces.c.namespace_id == namespace_id,
            namespaces.c.tenant_id == tenant_id,
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(
                delete(namespace_agent_grants).where(
                    namespace_agent_grants.c.namespace_id == namespace_id,
                    namespace_agent_grants.c.agent_id == agent_id,
                    namespace_agent_grants.c.namespace_id.in_(ns_owned),
                )
            )
        return result.rowcount > 0

    async def list_grant_agent_ids(self, tenant_id: str) -> list[str]:
        """Agents granted a space in this tenant, even with no memories."""
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(namespace_agent_grants.c.agent_id)
                    .select_from(
                        namespace_agent_grants.join(
                            namespaces,
                            namespaces.c.namespace_id
                            == namespace_agent_grants.c.namespace_id,
                        )
                    )
                    .where(namespaces.c.tenant_id == tenant_id)
                    .distinct()
                )
            ).fetchall()
        return [row[0] for row in rows if row[0]]

    async def remove_agent_grants(self, tenant_id: str, agent_id: str) -> int:
        """Drop this agent's grants in the tenant. Other agents stay."""
        owned = select(namespaces.c.namespace_id).where(
            namespaces.c.tenant_id == tenant_id
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(
                delete(namespace_agent_grants).where(
                    namespace_agent_grants.c.agent_id == agent_id,
                    namespace_agent_grants.c.namespace_id.in_(owned),
                )
            )
        return result.rowcount

    async def delete_namespace(self, tenant_id: str, namespace_id: str) -> bool:
        # Deleting the row is enough: FK ON DELETE rules cascade-delete the
        # namespace_agent_grants and SET NULL on actions.namespace_id, so
        # namespace-scoped memories revert to agent scope rather than vanish.
        async with self._engine.begin() as conn:
            result = await conn.execute(
                delete(namespaces).where(
                    namespaces.c.namespace_id == namespace_id,
                    namespaces.c.tenant_id == tenant_id,
                )
            )
        return result.rowcount > 0
