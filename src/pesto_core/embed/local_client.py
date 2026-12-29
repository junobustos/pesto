"""Local embedding client using sentence-transformers (CPU-friendly, no API key)."""

from __future__ import annotations

import asyncio
import atexit
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Default: small, fast, ~80MB, runs in ~2–4 GB RAM on CPU.
DEFAULT_MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
# Pin model contents. The local path override is useful for air-gapped installs.
DEFAULT_MODEL_REVISION = "c9745ed"

# Module-level thread pool for CPU-bound embedding work.
_EXECUTOR = ThreadPoolExecutor(max_workers=4)
atexit.register(_EXECUTOR.shutdown, wait=False)


def _default_model_id() -> str:
    """Use an explicit local model directory or the cached public model."""
    override = os.environ.get("PESTO_EMBED_MODEL_PATH")
    if override:
        if not Path(override).is_dir():
            raise ValueError("PESTO_EMBED_MODEL_PATH must be an existing directory")
        return override
    return DEFAULT_MODEL_ID


class LocalEmbedder:
    """Embedder using a local sentence-transformers model (e.g. all-MiniLM-L6-v2).

    CPU by default; no API key. Downloads once into the Hugging Face cache,
    or uses PESTO_EMBED_MODEL_PATH. Offline mode uses HF_HUB_OFFLINE=1.
    """

    def __init__(
        self,
        *,
        model_id: str | None = None,
        device: str | None = None,
    ) -> None:
        self._model_id = model_id if model_id is not None else _default_model_id()
        self._device = device or "cpu"
        self._model = None
        self._model_lock = threading.Lock()

    def _get_model(self):
        with self._model_lock:
            if self._model is None:
                if os.environ.get("PESTO_EMBED_STUB") == "1":
                    self._model = _StubEmbedder()
                    return self._model
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(
                    self._model_id,
                    device=self._device,
                    revision=(
                        DEFAULT_MODEL_REVISION
                        if self._model_id == DEFAULT_MODEL_ID
                        else None
                    ),
                    local_files_only=os.environ.get("HF_HUB_OFFLINE") == "1",
                    trust_remote_code=False,
                )
        return self._model

    async def warm_up(self) -> None:
        """Eagerly load the model off the event loop.

        Load during startup so readiness waits for the embedding model instead
        of making the first user request pay the model-loading cost.
        """
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(_EXECUTOR, self._get_model)

    def _embed_sync(self, text: str) -> list[float]:
        vec = self._get_model().encode(text, convert_to_numpy=True)
        return vec.flatten().tolist()

    def _embed_batch_sync(self, texts: list[str]) -> list[list[float]]:
        matrix = self._get_model().encode(texts, convert_to_numpy=True)
        return [row.tolist() for row in matrix]

    async def embed(self, text: str) -> list[float]:
        """Return the embedding vector for a single string."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_EXECUTOR, self._embed_sync, text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Return one embedding per text."""
        if not texts:
            return []
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_EXECUTOR, self._embed_batch_sync, texts)


class _StubEmbedder:
    """Deterministic 384-d vectors for CI smoke tests.

    Shared tokens land in the same buckets so a search can find a note
    that uses the same words. This is not a substitute for MiniLM.
    """

    def encode(self, texts, convert_to_numpy=True):
        import numpy as np

        single = isinstance(texts, str)
        items = [texts] if single else list(texts)
        rows = [_stub_vector(text) for text in items]
        matrix = np.asarray(rows, dtype=float)
        if single:
            return matrix[0]
        return matrix


def _stub_vector(text: str) -> list[float]:
    import hashlib
    import math

    vec = [0.0] * 384
    tokens = [
        token
        for token in "".join(ch.lower() if ch.isalnum() else " " for ch in text).split()
        if token
    ]
    if not tokens:
        vec[0] = 1.0
        return vec
    for token in tokens:
        digest = hashlib.sha256(token.encode()).digest()
        index = int.from_bytes(digest[:2], "little") % 384
        vec[index] += 1.0
    norm = math.sqrt(sum(value * value for value in vec)) or 1.0
    return [value / norm for value in vec]
