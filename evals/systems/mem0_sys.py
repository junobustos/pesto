"""Mem0 open-source (mem0ai), local Ollama, same chat model as Pesto.

Embeddings are the same MiniLM checkpoint via Mem0's Hugging Face embedder.
Isolation follows Mem0's filters: a private scope is its own user_id, a shared
space is one user_id with a distinct agent_id per writer. Search of a shared
space filters on user_id only. Mem0 2.0.1 does not expose a stable edge list
comparable to action_links, so link metrics are not scored.
"""

from __future__ import annotations

import asyncio
import os
import uuid

from evals.systems.base import SystemUnavailableError

K = 5


class Mem0System:
    name = "mem0"
    supports_links = False
    supports_archive = False

    def __init__(self) -> None:
        self.memory = None

    async def setup(self) -> None:
        os.environ.setdefault("MEM0_TELEMETRY", "false")
        try:
            from mem0 import Memory
        except Exception as exc:
            raise SystemUnavailableError(
                f"mem0ai is not importable ({type(exc).__name__}: {exc}). "
                "Install evals/requirements.txt. No Mem0 numbers were invented."
            ) from exc
        model = os.environ.get("PESTO_LLM_MODEL")
        base = os.environ.get("PESTO_LLM_BASE_URL", "http://127.0.0.1:11434/v1")
        # Mem0's Ollama client wants the server origin, not the OpenAI /v1 suffix.
        origin = base[: -len("/v1")] if base.rstrip("/").endswith("/v1") else base
        config = {
            "llm": {
                "provider": "ollama",
                "config": {
                    "model": model,
                    "temperature": 0,
                    "max_tokens": 800,
                    "ollama_base_url": origin,
                },
            },
            "embedder": {
                "provider": "huggingface",
                "config": {
                    "model": "sentence-transformers/all-MiniLM-L6-v2",
                    "embedding_dims": 384,
                    "model_kwargs": {},
                },
            },
            "vector_store": {
                "provider": "qdrant",
                "config": {
                    "collection_name": "pesto_eval_mem0_" + uuid.uuid4().hex[:8],
                    "embedding_model_dims": 384,
                    "path": "/tmp/pesto-eval-mem0-" + uuid.uuid4().hex[:8],
                    "on_disk": False,
                },
            },
            "history_db_path": "/tmp/pesto-eval-mem0-history.db",
        }
        try:
            self.memory = await asyncio.to_thread(Memory.from_config, config)
        except Exception as exc:
            raise SystemUnavailableError(
                "Mem0 Memory.from_config failed with the local Ollama and "
                f"MiniLM settings: {type(exc).__name__}: {exc}"
            ) from exc

    async def aclose(self) -> None:
        return None

    def _user(self, tenant: str, agent: str, space: str) -> str:
        if space == "only-you":
            return f"{tenant}-private-{agent}"
        return f"{tenant}-space-{space}"

    async def run_case(self, case: dict) -> dict:
        import time

        spaces = {s["name"]: s for s in case.get("spaces") or []}
        spaces.setdefault("only-you", {"name": "only-you", "kind": "private"})
        tenant = "m0" + uuid.uuid4().hex[:10]
        errors = []
        index = 0
        writes = case["writes"]
        while index < len(writes):
            write = writes[index]
            group = write.get("concurrent")
            batch = [write]
            index += 1
            if group:
                while index < len(writes) and writes[index].get("concurrent") == group:
                    batch.append(writes[index])
                    index += 1
            results = await asyncio.gather(
                *(self._add(tenant, item) for item in batch), return_exceptions=True
            )
            for item, result in zip(batch, results):
                if isinstance(result, Exception):
                    errors.append(
                        f"{item['local_id']}: {type(result).__name__}: {result}"
                    )
        queries = []
        for query in case["queries"]:
            started = time.perf_counter()
            denied = None
            hits: list[dict] = []
            try:
                if query.get("as_tenant") == "outsider":
                    hits = await self._search(query["text"], f"{tenant}-outsider", None)
                elif query["space"] == "only-you":
                    hits = await self._search(
                        query["text"],
                        self._user(tenant, query["agent"], "only-you"),
                        query["agent"],
                    )
                else:
                    spec = spaces.get(query["space"]) or {}
                    allowed = spec.get("read_policy", "grant") == "open" or query[
                        "agent"
                    ] in set(spec.get("agents") or [])
                    if not allowed:
                        denied = "forbidden"
                    else:
                        hits = await self._search(
                            query["text"],
                            self._user(tenant, query["agent"], query["space"]),
                            None,
                        )
            except Exception as exc:
                errors.append(f"{query['id']}: {type(exc).__name__}: {exc}")
            queries.append(
                {
                    "hits": hits,
                    "latency_s": time.perf_counter() - started,
                    "trace": None,
                    "access_denied": denied,
                    "unguarded_hit_count": None,
                }
            )
        return {
            "queries": queries,
            "links": [],
            "archived": [],
            "relations": [],
            "dream": None,
            "write_error": "; ".join(errors) if errors else None,
        }

    async def _add(self, tenant: str, write: dict) -> None:
        user = self._user(tenant, write["agent"], write["space"])

        def call():
            return self.memory.add(
                write["text"],
                user_id=user,
                agent_id=write["agent"],
                metadata={"local_id": write["local_id"], "agent": write["agent"]},
                infer=True,
            )

        await asyncio.wait_for(asyncio.to_thread(call), timeout=180)

    async def _search(self, text: str, user: str, agent: str | None) -> list[dict]:
        filters = {"user_id": user}
        if agent:
            filters["agent_id"] = agent

        def call():
            return self.memory.search(text, top_k=K, filters=filters)

        payload = await asyncio.wait_for(asyncio.to_thread(call), timeout=180)
        rows = payload.get("results") if isinstance(payload, dict) else payload
        hits = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            meta = row.get("metadata") or {}
            hits.append(
                {
                    "text": row.get("memory") or row.get("text") or "",
                    "agent": meta.get("agent") or row.get("agent_id"),
                    "native_id": row.get("id"),
                }
            )
        return hits[:K]
