"""Embedding clients for vector representations of text.

LocalEmbedder is the supported runtime backend. An existing database must retain
its embedding model unless an explicit re-embedding migration is performed.

To add a new model: implement the Embedder protocol (see base.Embedder) in a new
module and export it here.
"""

from .base import Embedder
from .local_client import LocalEmbedder

__all__ = [
    "Embedder",
    "LocalEmbedder",
]
