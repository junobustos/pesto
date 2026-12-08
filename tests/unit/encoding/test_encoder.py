"""Unit tests for the encoder (sectioned graph and value-node embeddings)."""

from pesto_core.encoding.encoder import Encoder
from pesto_core.long_term import LongTermMemory
from pesto_core.long_term.memory import EMBEDDING_ATTR, NODE_TYPE_ATTR, NODE_TYPES
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame import ReferenceFrame


class MockEmbedder:
    async def embed(self, text: str):
        return [0.0]

    async def embed_batch(self, texts: list):
        return [[0.0]] * len(texts)


async def test_domain_stored_as_single_node_not_chars() -> None:
    """Domain is string; encoder creates one value node 'work', not one per char."""

    class SingleValueEmbedder:
        async def embed(self, text: str):
            return [0.0]

        async def embed_batch(self, texts: list):
            return [[0.0]] * len(texts)

    encoder = Encoder()
    memory = Memory(
        action="Do something",
        reference_frame=ReferenceFrame(
            goals=[],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    ltm = LongTermMemory()
    await encoder.encode(memory, ltm, SingleValueEmbedder())
    value_nodes = [
        n for n, t in ltm.graph.nodes(data=NODE_TYPE_ATTR) if t == NODE_TYPES["value"]
    ]
    assert "work" in value_nodes
    assert "w" not in value_nodes
    assert "o" not in value_nodes


async def test_encode_attaches_embeddings_to_value_nodes() -> None:
    """encode() requires an embedder; value nodes get EMBEDDING_ATTR set."""

    class FixedEmbedder:
        async def embed(self, text: str):
            return [0.1, 0.2, 0.3]

        async def embed_batch(self, texts: list):
            return [[0.1, 0.2, 0.3]] * len(texts)

    encoder = Encoder()
    memory = Memory(
        action="I want a job",
        reference_frame=ReferenceFrame(
            goals=["find job"],
            entities=["resume"],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )
    ltm = LongTermMemory()
    await encoder.encode(memory, ltm, FixedEmbedder())
    value_nodes = [
        n for n, t in ltm.graph.nodes(data=NODE_TYPE_ATTR) if t == NODE_TYPES["value"]
    ]
    assert value_nodes
    for n in value_nodes:
        assert ltm.graph.nodes[n].get(EMBEDDING_ATTR) == [0.1, 0.2, 0.3]


async def test_encode_passes_action_text_embedding_to_ltm() -> None:
    """The whole action sentence is embedded in the same batch as the value
    nodes and handed to LongTermMemory.add as text_embedding (ADR-013)."""
    from unittest.mock import AsyncMock

    from pesto_core.encoding import Encoder
    from pesto_core.memory_base.schemas import Memory
    from pesto_core.reference_frame import ReferenceFrame

    embedded_texts: list[str] = []

    class RecordingEmbedder:
        async def embed(self, text: str):
            return [0.1] * 384

        async def embed_batch(self, texts: list):
            embedded_texts.extend(texts)
            return [[float(i)] * 384 for i, _ in enumerate(texts)]

    ltm = AsyncMock()
    ltm.store = None  # no-store mode: resolution passes through (LIT-043)
    ltm.add = AsyncMock(return_value={"action_id": 1})
    memory = Memory(
        action="The legacy service is the biggest technical blocker.",
        reference_frame=ReferenceFrame(
            goals=["unblock setup flow"],
            constraints=["legacy service"],
            field="work",
        ),
    )
    await Encoder().encode(memory, ltm, RecordingEmbedder())

    # action sentence is the FIRST text in the batch
    assert embedded_texts[0] == "The legacy service is the biggest technical blocker."
    kwargs = ltm.add.call_args.kwargs
    assert kwargs["text_embedding"] == [0.0] * 384


async def test_encode_resolves_values_before_embedding() -> None:
    """Resolution runs before the embed batch: a canonical hit from the store
    means the final embed batch and value_embeddings_by_domain carry the
    canonical string, with duplicates collapsed (LIT-043)."""
    from unittest.mock import AsyncMock, MagicMock

    from pesto_core.encoding import Encoder
    from pesto_core.memory_base.schemas import Memory
    from pesto_core.reference_frame import ReferenceFrame

    batches: list[list[str]] = []

    class RecordingEmbedder:
        async def embed(self, text: str):
            return [0.1] * 384

        async def embed_batch(self, texts: list):
            batches.append(list(texts))
            return [[0.1] * 384 for _ in texts]

    store = MagicMock()
    store.get_nearest_domain_value = AsyncMock(return_value=("customers", 0.92))
    ltm = MagicMock()
    ltm.store = store
    ltm.tenant_id = "t1"
    ltm.agent_id = "agent-1"
    ltm.add = AsyncMock(return_value={"action_id": 1})

    memory = Memory(
        action="Talked to enterprise customers about setup.",
        reference_frame=ReferenceFrame(
            entities=["enterprise customers", "customers"],
            field="work",
        ),
    )
    await Encoder().encode(memory, ltm, RecordingEmbedder())

    # final embed batch: action + the single canonical entity (deduped)
    final_batch = batches[-1]
    assert final_batch[0] == "Talked to enterprise customers about setup."
    assert final_batch.count("customers") == 1
    assert "enterprise customers" not in final_batch

    kwargs = ltm.add.call_args.kwargs
    args = ltm.add.call_args.args
    value_embeddings = (
        args[1] if len(args) > 1 else kwargs["value_embeddings_by_domain"]
    )
    assert [v for v, _ in value_embeddings["entities"]] == ["customers"]
