"""The local embedder and compatible implementations satisfy the protocol."""

from pesto_core.embed import Embedder, LocalEmbedder


class TestEmbedderProtocol:
    """Test that the Embedder protocol is well-defined and implementable."""

    def test_local_embedder_implements_protocol(self) -> None:
        """LocalEmbedder satisfies the protocol without loading a model."""
        client = LocalEmbedder()
        assert isinstance(client, Embedder)

    def test_any_class_with_embed_satisfies_protocol(self) -> None:
        """Any class with async embed(text) -> list[float] is an Embedder."""

        class MinimalEmbedder:
            async def embed(self, text: str) -> list[float]:
                return [0.0] * 4

            async def embed_batch(self, texts: list[str]) -> list[list[float]]:
                return [[0.0] * 4 for _ in texts]

        impl = MinimalEmbedder()
        assert isinstance(impl, Embedder)
