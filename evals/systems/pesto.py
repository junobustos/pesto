"""Pesto through the production library path.

Search, links, and dream are the same functions the HTTP server calls.
Namespace grants use pesto_server.access.check_namespace_access, which is
what the route calls before retrieve. The score uses that guarded result.
An unguarded count is recorded only as a diagnostic.
"""

from __future__ import annotations

import asyncio
import os
import uuid

from sqlalchemy import select, text

from evals.systems.base import SystemUnavailableError

K = 5


class _LockedTemperature:
    """Pass temperature 0 when a caller omits it.

    Reference-frame generation already passes 0. Dream gist and REM calls
    do not. Locking the default makes the weekly run comparable without
    editing product code.
    """

    def __init__(self, inner) -> None:
        self._inner = inner

    async def generate(self, prompt: str, **kwargs):
        kwargs.setdefault("temperature", 0)
        return await self._inner.generate(prompt, **kwargs)


def _compact_trace(trace, id_to_local: dict[int, str]) -> dict:
    final = []
    for action_id, score in list(trace.final or [])[:8]:
        neighbors = []
        for neighbor in trace.link_neighbors.get(action_id, []):
            neighbors.append(id_to_local.get(neighbor, neighbor))
        final.append(
            {
                "local_id": id_to_local.get(action_id),
                "action_id": action_id,
                "score": round(float(score), 4),
                "link_neighbors": neighbors,
                "link_bonus": trace.link_bonus.get(action_id),
                "text_score": trace.text_scores.get(action_id),
            }
        )
    return {"query_rf": trace.query_rf, "final": final}


class PestoSystem:
    name = "pesto"
    supports_links = True
    supports_archive = True

    def __init__(self) -> None:
        self.store = None
        self.embedder = None
        self.llm = None

    async def setup(self) -> None:
        from pesto_core.config import storage_backend

        backend = storage_backend()
        url = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")
        if backend == "postgres" and not url:
            raise SystemUnavailableError(
                "DATABASE_URL is not set. Postgres evals need a disposable "
                "Postgres with pgvector. Nothing was scored."
            )
        if not os.environ.get("PESTO_LLM_BASE_URL") or not os.environ.get(
            "PESTO_LLM_MODEL"
        ):
            raise SystemUnavailableError(
                "PESTO_LLM_BASE_URL and PESTO_LLM_MODEL must name the local "
                "model. Nothing was scored."
            )
        from evals.llm import ContextLockedLLM
        from pesto_core.embed.local_client import LocalEmbedder
        from pesto_core.long_term.factory import open_memory_store

        self.llm = _LockedTemperature(ContextLockedLLM())
        self.embedder = LocalEmbedder()
        self.store = open_memory_store(connection_string=url or None)
        await self.store.setup()

    async def aclose(self) -> None:
        if self.store is not None:
            await self.store.close()

    async def run_case(self, case: dict) -> dict:
        from pesto_core.long_term.activation_retrieval import RetrievalTrace
        from pesto_core.memory_base.memory import MemoryBase
        from pesto_core.memory_base.schemas import MemoryProvenance
        from pesto_server.access import check_namespace_access

        tenant = "eval_" + uuid.uuid4().hex[:12]
        spaces = {s["name"]: s for s in case.get("spaces") or []}
        spaces.setdefault("only-you", {"name": "only-you", "kind": "private"})
        agents = sorted(
            {w["agent"] for w in case["writes"]} | {q["agent"] for q in case["queries"]}
        )
        bases = {}
        for agent in agents:
            bases[agent] = MemoryBase(
                embedder=self.embedder,
                store=self.store,
                tenant_id=tenant,
                agent_id=agent,
                llm_client=self.llm,
                stm_rf_concurrency=1,
            )
        ns_ids: dict[str, str] = {}
        try:
            for name, space in spaces.items():
                if space.get("kind", "private") != "shared":
                    continue
                created = await self.store.create_namespace_with_agents(
                    tenant,
                    name,
                    space.get("read_policy", "grant"),
                    space.get("write_policy", "grant"),
                    list(space.get("agents") or []),
                )
                ns_ids[name] = created["namespace_id"]
            local_to_action: dict[str, int] = {}
            used: set[int] = set()
            write_error = None
            try:
                await self._write_all(
                    case,
                    bases,
                    ns_ids,
                    local_to_action,
                    used,
                    MemoryProvenance,
                    tenant,
                )
            except Exception as exc:
                write_error = f"{type(exc).__name__}: {exc}"
            for write in case["writes"]:
                if write.get("pin") and write["local_id"] in local_to_action:
                    await self.store.set_memory_pinned(
                        tenant, local_to_action[write["local_id"]], True
                    )
            dream = None
            if case.get("dream") and write_error is None:
                dream = await self._dream(case, bases, ns_ids, tenant)
            id_to_local = {action: local for local, action in local_to_action.items()}
            queries = []
            for query in case["queries"]:
                queries.append(
                    await self._search(
                        case,
                        query,
                        bases,
                        ns_ids,
                        tenant,
                        id_to_local,
                        RetrievalTrace,
                        check_namespace_access,
                    )
                )
            links, archived, relations = await self._graph(tenant, id_to_local)
            return {
                "queries": queries,
                "links": links,
                "archived": archived,
                "relations": relations,
                "dream": dream,
                "write_error": write_error,
            }
        finally:
            for base in bases.values():
                await base.aclose()

    async def _write_all(
        self, case, bases, ns_ids, local_to_action, used, provenance_cls, tenant
    ):
        index = 0
        writes = case["writes"]
        while index < len(writes):
            write = writes[index]
            group = write.get("concurrent")
            if group:
                batch = []
                while index < len(writes) and writes[index].get("concurrent") == group:
                    batch.append(writes[index])
                    index += 1
                await asyncio.gather(
                    *(
                        self._enqueue(item, bases, ns_ids, provenance_cls)
                        for item in batch
                    )
                )
                for base in bases.values():
                    await base.flush()
                for item in batch:
                    await self._capture(item, ns_ids, local_to_action, used, tenant)
            else:
                await self._enqueue(write, bases, ns_ids, provenance_cls)
                await bases[write["agent"]].flush()
                await self._capture(write, ns_ids, local_to_action, used, tenant)
                index += 1

    async def _enqueue(self, write, bases, ns_ids, provenance_cls):
        provenance = None
        if write.get("provenance"):
            provenance = provenance_cls(**write["provenance"])
        namespace = None
        if write["space"] != "only-you":
            namespace = ns_ids[write["space"]]
        await bases[write["agent"]].add(
            write["text"], namespace_id=namespace, provenance=provenance
        )

    async def _capture(self, write, ns_ids, local_to_action, used, tenant):
        namespace = None if write["space"] == "only-you" else ns_ids[write["space"]]
        rows = await self._recent(write, namespace, tenant)
        for action_id, action_text, _created in rows:
            if action_text == write["text"] and action_id not in used:
                local_to_action[write["local_id"]] = action_id
                used.add(action_id)
                return
        raise RuntimeError(
            f"Pesto accepted {write['local_id']} but the row was not listed"
        )

    async def _recent(self, write, namespace, tenant):
        from pesto_core.long_term.schema import actions

        async with self.store._engine.connect() as conn:
            q = (
                select(actions.c.id, actions.c.action_text, actions.c.created_at)
                .where(actions.c.tenant_id == tenant)
                .where(actions.c.action_text == write["text"])
                .where(actions.c.agent_id == write["agent"])
                .order_by(actions.c.id.desc())
                .limit(5)
            )
            if namespace is None:
                q = q.where(actions.c.namespace_id.is_(None))
            else:
                q = q.where(actions.c.namespace_id == namespace)
            rows = (await conn.execute(q)).fetchall()
        return [(row[0], row[1], row[2]) for row in rows]

    async def _dream(self, case, bases, ns_ids, tenant) -> dict:
        if case.get("age_before_dream_hours"):
            hours = int(case["age_before_dream_hours"])
            async with self.store._engine.begin() as conn:
                await conn.execute(
                    text(
                        "UPDATE actions SET created_at = created_at "
                        "- make_interval(hours => :hours) "
                        "WHERE tenant_id = :tenant"
                    ),
                    {"hours": hours, "tenant": tenant},
                )
        reports = []
        private_agents = sorted(
            {w["agent"] for w in case["writes"] if w["space"] == "only-you"}
        )
        for agent in private_agents:
            reports.append(
                {"scope": f"agent:{agent}", "report": await bases[agent].dream()}
            )
        for name, namespace in ns_ids.items():
            members = [w["agent"] for w in case["writes"] if w["space"] == name]
            agent = members[0] if members else next(iter(bases))
            reports.append(
                {
                    "scope": f"namespace:{name}",
                    "report": await bases[agent].dream(namespace_id=namespace),
                }
            )
        return {"reports": reports}

    async def _search(
        self,
        case,
        query,
        bases,
        ns_ids,
        tenant,
        id_to_local,
        trace_cls,
        check_access,
    ) -> dict:
        import time

        del case
        agent = query["agent"]
        denied = None
        unguarded = None
        if query.get("as_tenant") == "outsider":
            from pesto_core.memory_base.memory import MemoryBase

            outsider = MemoryBase(
                embedder=self.embedder,
                store=self.store,
                tenant_id=tenant + "_outsider",
                agent_id=agent,
                llm_client=self.llm,
                stm_rf_concurrency=1,
            )
            trace = trace_cls(query_text=query["text"])
            started = time.perf_counter()
            try:
                rows = await outsider.retrieve_with_ids(
                    query["text"], top_k=K, trace=trace
                )
            finally:
                await outsider.aclose()
            latency = time.perf_counter() - started
            return self._pack(rows, latency, trace, id_to_local, denied, unguarded)
        space = query["space"]
        trace = trace_cls(query_text=query["text"])
        started = time.perf_counter()
        if space == "only-you":
            rows = await bases[agent].retrieve_with_ids(
                query["text"], top_k=K, trace=trace
            )
        else:
            namespace = ns_ids[space]
            denied = await check_access(self.store, tenant, namespace, agent, "read")
            if denied:
                rows = []
                if query.get("leakage"):
                    probe = trace_cls(query_text=query["text"])
                    unguarded_rows = await bases[agent].retrieve_with_ids(
                        query["text"], top_k=K, namespace_id=namespace, trace=probe
                    )
                    unguarded = len(unguarded_rows)
            else:
                rows = await bases[agent].retrieve_with_ids(
                    query["text"], top_k=K, namespace_id=namespace, trace=trace
                )
        latency = time.perf_counter() - started
        return self._pack(rows, latency, trace, id_to_local, denied, unguarded)

    def _pack(self, rows, latency, trace, id_to_local, denied, unguarded) -> dict:
        hits = [
            {
                "text": row["text"],
                "agent": row.get("source_agent_id"),
                "native_id": row["id"],
                "local_id": id_to_local.get(row["id"]),
            }
            for row in rows
        ]
        return {
            "hits": hits,
            "latency_s": latency,
            "trace": _compact_trace(trace, id_to_local),
            "access_denied": denied,
            "unguarded_hit_count": unguarded,
        }

    async def _graph(self, tenant: str, id_to_local: dict[int, str]):
        async with self.store._engine.connect() as conn:
            link_rows = (
                await conn.execute(
                    text(
                        """
                        SELECT l.action_id_1, l.action_id_2
                        FROM action_links l
                        JOIN actions a ON a.id = l.action_id_1
                        WHERE a.tenant_id = :tenant
                        """
                    ),
                    {"tenant": tenant},
                )
            ).fetchall()
            state_rows = (
                await conn.execute(
                    text(
                        """
                        SELECT id, archived_at IS NOT NULL
                        FROM actions
                        WHERE tenant_id = :tenant
                        """
                    ),
                    {"tenant": tenant},
                )
            ).fetchall()
            relation_rows = (
                await conn.execute(
                    text(
                        """
                        SELECT from_action_id, to_action_id, relation_type
                        FROM memory_relations
                        WHERE tenant_id = :tenant
                        """
                    ),
                    {"tenant": tenant},
                )
            ).fetchall()
        links = []
        for left, right in link_rows:
            a = id_to_local.get(left)
            b = id_to_local.get(right)
            if a and b:
                links.append(tuple(sorted((a, b))))
        archived = [
            id_to_local[row[0]]
            for row in state_rows
            if row[1] and row[0] in id_to_local
        ]
        relations = [
            {
                "from": id_to_local.get(row[0], row[0]),
                "to": id_to_local.get(row[1], row[1]),
                "type": row[2],
            }
            for row in relation_rows
        ]
        return links, archived, relations
