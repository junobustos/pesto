"""Disposable HTTP server for the synthetic desktop command-layer smoke test."""

import hashlib
import math
from contextlib import asynccontextmanager

from pesto_core.long_term.postgres_store import PostgresMemoryStore
from pesto_server.app import create_app, get_app_state

store = PostgresMemoryStore()
app = create_app(store=store)
original_lifespan = app.router.lifespan_context


def _hash_vec(text: str) -> list[float]:
    """Stable 384-d vector. Shared words land in the same buckets."""
    vector = [0.0] * 384
    tokens = [
        token
        for token in "".join(ch.lower() if ch.isalnum() else " " for ch in text).split()
        if token
    ] or ["empty"]
    for token in tokens:
        digest = hashlib.sha256(token.encode()).digest()
        sign = 1.0 if digest[2] % 2 == 0 else -1.0
        vector[int.from_bytes(digest[:2], "big") % 384] += sign
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


class _StubEmbedder:
    async def embed(self, text: str) -> list[float]:
        return _hash_vec(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [_hash_vec(text) for text in texts]


class _StubLLM:
    async def generate(self, prompt: str, **kwargs: object) -> str:
        del prompt, kwargs
        return (
            '{"goals":["remember"],"entities":[],"emotional_valence":[],'
            '"temporal_scope":["present"],"constraints":[],"field":"work"}'
        )


@asynccontextmanager
async def lifespan(application):
    await store.setup()
    try:
        async with original_lifespan(application):
            # No model downloads or external inference in the synthetic smoke test.
            pool = get_app_state().pool
            pool._embedder = _StubEmbedder()
            pool._llm_client = _StubLLM()
            yield
    finally:
        await store.close()


app.router.lifespan_context = lifespan
