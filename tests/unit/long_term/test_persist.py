"""Unit tests for store_gist (ADR-015 Phase 2 persistence).

A gist is a real memory: it must enter the store with everything the ordinary
encode path provides — per-domain value embeddings AND the whole-sentence
text_embedding that powers the ADR-013 gist channel. A gist without a text
embedding is invisible to exactly the retrieval channel its archived sources
participated in.
"""

from __future__ import annotations

from types import SimpleNamespace

from pesto_core.long_term.consolidation.persist import store_gist


class RecordingEmbedder:
    """Returns a distinct vector per text so callers' mappings are checkable."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self._by_text: dict[str, list[float]] = {}

    async def embed_batch(self, texts):
        self.calls.append(list(texts))
        out = []
        for text in texts:
            if text not in self._by_text:
                self._by_text[text] = [float(len(self._by_text) + 1), 0.0, 0.0]
            out.append(self._by_text[text])
        return out

    def vector_for(self, text: str) -> list[float]:
        return self._by_text[text]


class RecordingStore:
    def __init__(self):
        self.add_memory_calls: list[dict] = []

    async def add_memory(
        self,
        tenant_id,
        agent_id,
        memory,
        value_embeddings_by_domain,
        *,
        salience,
        namespace_id=None,
        text_embedding=None,
    ):
        self.add_memory_calls.append(
            dict(
                tenant_id=tenant_id,
                agent_id=agent_id,
                memory=memory,
                value_embeddings_by_domain=value_embeddings_by_domain,
                salience=salience,
                namespace_id=namespace_id,
                text_embedding=text_embedding,
            )
        )
        return {"action_id": 42, "links_created": 0, "linked_action_ids": []}


def _gist_memory(action="team prefers async standups", **rf):
    return SimpleNamespace(action=action, reference_frame=rf)


class TestStoreGist:
    async def test_gist_gets_text_embedding_of_its_action(self) -> None:
        store, embedder = RecordingStore(), RecordingEmbedder()
        memory = _gist_memory(goals=["run standups async"], entities=["the team"])
        await store_gist(
            store, embedder, "t1", memory, 0.7, agent_id="a1", namespace_id=None
        )
        call = store.add_memory_calls[0]
        assert call["text_embedding"] == embedder.vector_for(memory.action)

    async def test_action_and_values_embedded_in_one_batch(self) -> None:
        store, embedder = RecordingStore(), RecordingEmbedder()
        memory = _gist_memory(goals=["run standups async"], entities=["the team"])
        await store_gist(
            store, embedder, "t1", memory, 0.7, agent_id="a1", namespace_id=None
        )
        assert len(embedder.calls) == 1
        assert set(embedder.calls[0]) == {
            memory.action,
            "run standups async",
            "the team",
        }
        by_domain = store.add_memory_calls[0]["value_embeddings_by_domain"]
        assert by_domain["goals"] == [
            ("run standups async", embedder.vector_for("run standups async"))
        ]
        assert by_domain["entities"] == [("the team", embedder.vector_for("the team"))]

    async def test_gist_with_no_values_still_gets_text_embedding(self) -> None:
        store, embedder = RecordingStore(), RecordingEmbedder()
        memory = _gist_memory()
        await store_gist(
            store, embedder, "t1", memory, 0.5, agent_id="a1", namespace_id=None
        )
        call = store.add_memory_calls[0]
        assert call["text_embedding"] == embedder.vector_for(memory.action)
        assert all(v == [] for v in call["value_embeddings_by_domain"].values())
