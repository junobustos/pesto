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
