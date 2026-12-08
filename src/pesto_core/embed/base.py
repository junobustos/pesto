"""Model-agnostic interface for embedding clients.

Implement this protocol to supply a compatible embedding backend.
Use the same env/constructor pattern as pesto_core.llm for consistency.

Adding a new model:
  - Create a new module (e.g. local_client.py) with a class that implements
    embed(self, text: str) -> list[float] and embed_batch.
  - Export the class from embed/__init__.py; LocalEmbedder is the runtime backend.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """Protocol for embedding clients.

    Implement embed() and embed_batch() so that callers can swap backends
    without code changes. Adding a new model means implementing this protocol
    and exporting it from the package.
    """

    async def embed(self, text: str) -> list[float]:
        """Return a single embedding vector for the given text."""
        ...

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Return one embedding vector per text."""
        ...
