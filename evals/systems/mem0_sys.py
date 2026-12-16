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

from evals.ollama_context import (
    CONTEXT_LENGTH,
    Mem0ContextError,
    ThreadObservation,
    bind_memory_client,
    raise_if_overflow,
)
from evals.systems.base import SystemUnavailableError

K = 5


def _stored_count(result) -> int:
    rows = (result or {}).get("results") if isinstance(result, dict) else []
    return sum(1 for row in rows or [] if isinstance(row, dict))


class Mem0System:
    name = "mem0"
    supports_links = False
    supports_archive = False

    def __init__(self) -> None:
        self.memory = None
        self.configuration = None
        self._observation = ThreadObservation()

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
            bind_memory_client(self.memory, self._observation)
            self.configuration = await asyncio.to_thread(self._confirm, model)
        except SystemUnavailableError:
            raise
        except Exception as exc:
            raise SystemUnavailableError(
                "Mem0 Memory.from_config failed with the local Ollama and "
                f"MiniLM settings: {type(exc).__name__}: {exc}"
            ) from exc

    def _confirm(self, model: str) -> dict:
        """Fail closed unless Mem0's default hybrid pieces actually loaded.

        The chat model and the embedder are pinned to the shared local stack.
        Everything else here is Mem0 2.0.1's own default: infer=True on add,
        Qdrant with a bm25 sparse slot, fastembed Qdrant/bm25, and spaCy
        en_core_web_sm for entities and lemma tokenization.
        """
        import mem0
        from mem0.utils.spacy_models import get_nlp_full, get_nlp_lemma

        full = get_nlp_full()
        lemma = get_nlp_lemma()
        if full is None or lemma is None:
            raise SystemUnavailableError(
                "spaCy en_core_web_sm did not load. Mem0 would lemmatize and "
                "extract entities without its documented English model. "
                "Install evals/requirements.txt. No Mem0 numbers were produced."
            )
        store = self.memory.vector_store
        encoder = store._get_bm25_encoder()
        has_slot = bool(getattr(store, "_has_bm25_slot", False))
        if encoder is None or not has_slot:
            raise SystemUnavailableError(
                "Mem0's BM25 channel is off "
                f"(encoder={encoder is not None}, bm25_slot={has_slot}). "
                "fastembed Qdrant/bm25 has to load into a fresh Qdrant "
                "collection. No Mem0 numbers were produced."
            )
        return {
            "package": getattr(mem0, "__version__", "2.0.1"),
            "infer": True,
            "vector_store": "qdrant",
            "bm25": "fastembed Qdrant/bm25",
            "bm25_slot": True,
            "spacy_model": "en_core_web_sm",
            "llm_provider": "ollama",
            "llm_model": model,
            "llm_temperature": 0,
            "llm_context_length": CONTEXT_LENGTH,
            "embedder": "huggingface sentence-transformers/all-MiniLM-L6-v2",
            "documented_default": (
                "infer=True, Qdrant hybrid search with a bm25 sparse slot, "
                "fastembed Qdrant/bm25, and spaCy en_core_web_sm are Mem0 "
                "2.0.1's OSS defaults. The chat model and the dense embedder "
                "are pinned to the same local stack as Pesto so the comparison "
                "is the memory layer, not a hosted embedding API."
            ),
        }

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
        additions: list[dict] = []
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
                if isinstance(result, Mem0ContextError):
                    raise result
                if isinstance(result, Exception):
                    errors.append(
                        f"{item['local_id']}: {type(result).__name__}: {result}"
                    )
                    additions.append(
                        {
                            "local_id": item["local_id"],
                            "added": 0,
                            "text": "",
                            "error": f"{type(result).__name__}: {result}",
                        }
                    )
                else:
                    rows = (
                        (result or {}).get("results")
                        if isinstance(result, dict)
                        else []
                    )
                    if not rows:
                        additions.append(
                            {"local_id": item["local_id"], "added": 0, "text": ""}
                        )
                    for row in rows or []:
                        if not isinstance(row, dict):
                            continue
                        additions.append(
                            {
                                "local_id": item["local_id"],
                                "added": 1,
                                "event": row.get("event"),
                                "text": row.get("memory") or "",
                            }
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
        stored = list(additions)
        stored.extend(await self._dump(tenant, case))
        return {
            "queries": queries,
            "links": [],
            "archived": [],
            "relations": [],
            "dream": None,
            "stored": stored,
            "write_error": "; ".join(errors) if errors else None,
        }

    async def _dump(self, tenant: str, case: dict) -> list[dict]:
        scopes: set[tuple[str, str | None]] = set()
        for write in case["writes"]:
            user = self._user(tenant, write["agent"], write["space"])
            if write["space"] == "only-you":
                scopes.add((user, write["agent"]))
            else:
                scopes.add((user, None))

        def call():
            found = []
            for user, agent in scopes:
                filters = {"user_id": user}
                if agent:
                    filters["agent_id"] = agent
                payload = self.memory.get_all(filters=filters, top_k=100)
                rows = payload.get("results") if isinstance(payload, dict) else []
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    meta = row.get("metadata") or {}
                    found.append(
                        {
                            "text": row.get("memory") or "",
                            "agent": meta.get("agent") or row.get("agent_id") or agent,
                            "user_id": user,
                            "source": "get_all",
                        }
                    )
            return found

        try:
            return await asyncio.wait_for(asyncio.to_thread(call), timeout=60)
        except Exception as exc:
            return [{"text": "", "added": 0, "error": f"get_all: {exc}"}]

    async def _add(self, tenant: str, write: dict):
        user = self._user(tenant, write["agent"], write["space"])

        def call():
            self._observation.reset()
            try:
                result = self.memory.add(
                    write["text"],
                    user_id=user,
                    agent_id=write["agent"],
                    metadata={"local_id": write["local_id"], "agent": write["agent"]},
                    infer=True,
                )
            except Mem0ContextError:
                raise
            except Exception as exc:
                raise_if_overflow(self._observation, error=exc, stored=0)
                raise
            raise_if_overflow(
                self._observation,
                error=None,
                stored=_stored_count(result),
            )
            return result

        return await asyncio.wait_for(asyncio.to_thread(call), timeout=300)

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
