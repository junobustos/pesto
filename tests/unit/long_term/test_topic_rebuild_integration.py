"""Topic gist rebuilds: one lease, compare-and-swap publish, crash retry.

Postgres only. The language model and embedder are fakes. Source memories
are inserted directly so the test does not depend on reference-frame generation.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from sqlalchemy import select

from pesto_core.long_term.activation_retrieval import rank_candidates
from pesto_core.long_term.consolidation.topic_rebuild import TopicRebuilder
from pesto_core.long_term.schema import actions, memory_derivations
from pesto_core.long_term.topics import TopicError
from pesto_core.memory_base import MemoryBase
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")
DIM = 384


@pytest.fixture(scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as opened:
        yield opened


@pytest.fixture
def tenant():
    return f"rebuild_{uuid.uuid4().hex[:12]}"


def _memory(text_: str) -> Memory:
    return Memory(action=text_, reference_frame=ReferenceFrame(entities=["rover"]))


def _unit(index: int, value: float = 1.0) -> list[float]:
    vector = [0.0] * DIM
    vector[index] = value
    return vector


class ScriptedEmbedder:
    def __init__(self, mapping: dict[str, list[float]] | None = None):
        self.mapping = mapping or {}

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.mapping.get(text, _unit(2)) for text in texts]


class GistLLM:
    def __init__(self, gist: str = "The rover inspects the pond.") -> None:
        self.gist = gist
        self.prompts: list[str] = []
        self.gate: asyncio.Event | None = None
        self.entered: asyncio.Event | None = None
        self.calls = 0

    async def generate(self, prompt: str, **_kwargs) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        if self.entered is not None and self.calls == 1:
            self.entered.set()
            assert self.gate is not None
            await self.gate.wait()
        if prompt.rstrip().endswith("RELATED (YES/NO):"):
            return "NO"
        if prompt.rstrip().endswith("QUERIES:"):
            return ""
        return json.dumps({"gist": self.gist})


def _rebuilder(store, tenant: str, llm: GistLLM, embedder=None) -> TopicRebuilder:
    return TopicRebuilder(
        store,
        embedder or ScriptedEmbedder(),
        llm,
        tenant,
        agent_id="writer",
    )


async def _namespace(store, tenant: str) -> str:
    created = await store.create_namespace_with_agents(
        tenant, f"wiki-{uuid.uuid4().hex[:8]}", "grant", "grant", ["writer"]
    )
    return created["namespace_id"]


async def _topic(store, tenant: str, namespace_id: str, slug: str = "rover") -> dict:
    return await store.create_topic(tenant, namespace_id, slug, "writer")


async def _attach(
    store,
    tenant: str,
    namespace_id: str,
    topic_id: int,
    text_: str,
    *,
    pinned: bool = False,
) -> int:
    info = await store.add_memory(
        tenant,
        "writer",
        _memory(text_),
        {},
        namespace_id=namespace_id,
        topic_id=topic_id,
    )
    action_id = info["action_id"]
    if pinned:
        assert await store.set_memory_pinned(tenant, action_id, True) is True
    return action_id


async def _page(store, tenant: str, namespace_id: str, slug: str = "rover") -> dict:
    page = await store.get_topic(tenant, namespace_id, slug)
    assert page is not None
    return page


async def test_two_claims_only_one_locks_the_topic(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "pond inspection")
    first, second = await asyncio.gather(
        store.claim_topic_rebuild(
            tenant, namespace_id=namespace_id, slug="rover", include_idle=True
        ),
        store.claim_topic_rebuild(
            tenant, namespace_id=namespace_id, slug="rover", include_idle=True
        ),
    )
    won = [claim for claim in (first, second) if claim is not None]
    assert len(won) == 1
    assert won[0]["claim_generation"] >= 1


async def test_concurrent_rebuild_only_one_worker_publishes(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "pond inspection")
    llm = GistLLM()
    llm.entered = asyncio.Event()
    llm.gate = asyncio.Event()
    rebuilder = _rebuilder(store, tenant, llm)

    first = asyncio.create_task(rebuilder.rebuild_slug(namespace_id, "rover"))
    await llm.entered.wait()
    second = await rebuilder.rebuild_slug(namespace_id, "rover")
    assert second["status"] == "busy"
    llm.gate.set()
    published = await first

    assert published["status"] == "published"
    assert llm.calls == 1
    page = await _page(store, tenant, namespace_id)
    assert page["gist_revision"] == 1
    assert page["gist"]["text"] == "The rover inspects the pond."
    assert page["gist_origin"] == "dream"
    assert len(page["versions"]) == 1


async def test_manual_edit_racing_a_rebuild_is_not_overwritten(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "pond inspection")

    async def edit(claim: dict) -> None:
        await store.set_topic_gist(
            tenant,
            namespace_id,
            "rover",
            "Manual page.",
            claim["gist_revision"],
            "writer",
            text_embedding=_unit(1),
            origin="manual",
        )

    llm = GistLLM(gist="Dream page that must not win.")
    rebuilder = TopicRebuilder(
        store,
        ScriptedEmbedder(),
        llm,
        tenant,
        agent_id="writer",
        before_publish=edit,
    )
    result = await rebuilder.rebuild_slug(namespace_id, "rover")
    assert result["status"] == "conflict"
    page = await _page(store, tenant, namespace_id)
    assert page["gist"]["text"] == "Manual page."
    assert page["gist_origin"] == "manual"
    assert page["gist_revision"] == 1
    assert [version["text"] for version in page["versions"]] == ["Manual page."]

    follow = await _rebuilder(store, tenant, GistLLM()).rebuild_slug(
        namespace_id, "rover"
    )
    assert follow["status"] == "skipped_protected"
    again = await _page(store, tenant, namespace_id)
    assert again["gist"]["text"] == "Manual page."
    assert again["gist_revision"] == 1


async def test_crash_mid_rebuild_then_retry_publishes_once(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "pond inspection")

    claim = await store.claim_topic_rebuild(
        tenant, namespace_id=namespace_id, slug="rover", include_idle=True
    )
    assert claim is not None
    recovered = await store.recover_stuck_topic_rebuilds(
        tenant, older_than_seconds=0, namespace_id=namespace_id
    )
    assert recovered == 1
    assert (
        await store.finish_topic_rebuild(
            claim["topic_id"], claim_generation=claim["claim_generation"]
        )
        is False
    )
    with pytest.raises(TopicError) as lost:
        await store.set_topic_gist(
            tenant,
            namespace_id,
            "rover",
            "stale worker",
            claim["gist_revision"],
            "writer",
            text_embedding=_unit(0),
            origin="dream",
            claim_generation=claim["claim_generation"],
            enforce_protection=True,
        )
    assert lost.value.code == "claim_lost"
    assert (await _page(store, tenant, namespace_id))["gist"] is None

    first = await _rebuilder(store, tenant, GistLLM()).rebuild_slug(
        namespace_id, "rover"
    )
    assert first["status"] == "published"
    page = await _page(store, tenant, namespace_id)
    assert page["gist_revision"] == 1

    # Publish succeeded, then the worker died before finish. Recovery must
    # not let that worker publish again, and the retry must not add a version.
    second_claim = await store.claim_topic_rebuild(
        tenant, namespace_id=namespace_id, slug="rover", include_idle=True
    )
    assert second_claim is not None
    await store.set_topic_gist(
        tenant,
        namespace_id,
        "rover",
        "Published then crashed.",
        second_claim["gist_revision"],
        "writer",
        text_embedding=_unit(0),
        origin="dream",
        source_ids=[source["action_id"] for source in second_claim["sources"]],
        provenance={
            "v": 1,
            "source_type": "derived",
            "source_id": "wiki:rover",
            "verified": False,
            "rebuild_fingerprint": second_claim["fingerprint"],
        },
        claim_generation=second_claim["claim_generation"],
        enforce_protection=True,
    )
    assert (
        await store.recover_stuck_topic_rebuilds(
            tenant, older_than_seconds=0, namespace_id=namespace_id
        )
        == 1
    )
    with pytest.raises(TopicError) as stale:
        await store.set_topic_gist(
            tenant,
            namespace_id,
            "rover",
            "second publish from the dead worker",
            2,
            "writer",
            text_embedding=_unit(0),
            origin="dream",
            claim_generation=second_claim["claim_generation"],
            enforce_protection=True,
        )
    assert stale.value.code == "claim_lost"
    retry = await _rebuilder(
        store, tenant, GistLLM(gist="should not be written")
    ).rebuild_slug(namespace_id, "rover")
    assert retry["status"] == "unchanged"
    final = await _page(store, tenant, namespace_id)
    assert final["gist_revision"] == 2
    assert final["gist"]["text"] == "Published then crashed."
    assert [version["text"] for version in final["versions"]] == [
        "The rover inspects the pond.",
        "Published then crashed.",
    ]
    assert final["versions"][0]["superseded_at"] is not None
    assert final["versions"][1]["superseded_at"] is None


async def test_invalid_model_output_keeps_the_current_gist(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "pond inspection")
    kept = await store.set_topic_gist(
        tenant,
        namespace_id,
        "rover",
        "Keep this page.",
        0,
        "writer",
        origin="dream",
        text_embedding=_unit(0),
    )
    assert kept["gist_origin"] == "dream"

    class Broken:
        async def generate(self, prompt: str, **_kwargs) -> str:
            return "this is not a gist object"

    result = await _rebuilder(store, tenant, Broken()).rebuild_slug(
        namespace_id, "rover"
    )
    assert result["status"] == "invalid_output"
    page = await _page(store, tenant, namespace_id)
    assert page["gist"]["text"] == "Keep this page."
    assert page["gist_revision"] == 1
    assert page["rebuild_error"]
    assert "invalid gist output" in page["rebuild_error"]
    assert len(page["versions"]) == 1


async def test_pinned_sources_are_included_and_protected_gists_stay(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    pinned_id = await _attach(
        store,
        tenant,
        namespace_id,
        topic["topic_id"],
        "pinned pond fact",
        pinned=True,
    )
    fresh_id = await _attach(
        store, tenant, namespace_id, topic["topic_id"], "new wheel count"
    )
    old_id = await _attach(
        store, tenant, namespace_id, topic["topic_id"], "old wheel count"
    )
    await store.add_relation(tenant, fresh_id, old_id, "supersedes", "writer")
    await store.set_topic_gist(
        tenant,
        namespace_id,
        "rover",
        "Hand written page.",
        0,
        "writer",
        text_embedding=_unit(3),
    )

    skipped = GistLLM()
    blocked = await _rebuilder(store, tenant, skipped).rebuild_slug(
        namespace_id, "rover"
    )
    assert blocked["status"] == "skipped_protected"
    assert skipped.calls == 0
    assert (await _page(store, tenant, namespace_id))["gist"]["text"] == (
        "Hand written page."
    )

    await store.update_topic(
        tenant,
        namespace_id,
        "rover",
        allow_dream_overwrite=True,
        update_allow_dream_overwrite=True,
    )
    llm = GistLLM(gist="Pinned pond fact and the new wheel count.")
    published = await _rebuilder(store, tenant, llm).rebuild_slug(namespace_id, "rover")
    assert published["status"] == "published"
    assert len(llm.prompts) == 1
    prompt = llm.prompts[0]
    assert "pinned pond fact" in prompt
    assert "new wheel count" in prompt
    assert "old wheel count" not in prompt
    page = await _page(store, tenant, namespace_id)
    assert page["gist"]["text"] == "Pinned pond fact and the new wheel count."
    assert page["gist_origin"] == "dream"
    assert page["versions"][0]["text"] == "Hand written page."
    assert page["versions"][0]["superseded_at"] is not None
    # pinned source stays live; the rebuild does not archive evidence
    async with store._engine.connect() as conn:
        states = (
            await conn.execute(
                select(actions.c.id, actions.c.archived_at).where(
                    actions.c.id.in_([pinned_id, fresh_id, old_id])
                )
            )
        ).all()
        derived = (
            await conn.execute(
                select(memory_derivations.c.source_id).where(
                    memory_derivations.c.derived_id == page["current_gist_id"]
                )
            )
        ).all()
    assert {row[0]: row[1] for row in states} == {
        pinned_id: None,
        fresh_id: None,
        old_id: None,
    }
    assert {row[0] for row in derived} == {pinned_id, fresh_id}

    same = await _rebuilder(store, tenant, GistLLM(gist="do not write")).rebuild_slug(
        namespace_id, "rover"
    )
    assert same["status"] == "unchanged"
    assert (await _page(store, tenant, namespace_id))["gist_revision"] == page[
        "gist_revision"
    ]

    await store.update_topic(
        tenant,
        namespace_id,
        "rover",
        allow_dream_overwrite=False,
        update_allow_dream_overwrite=True,
    )
    await store.set_topic_pinned(tenant, namespace_id, "rover", True)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "a newer fact")
    protected = await _rebuilder(store, tenant, GistLLM()).rebuild_slug(
        namespace_id, "rover"
    )
    assert protected["status"] == "skipped_protected"
    assert (await _page(store, tenant, namespace_id))["gist"]["text"] == (
        "Pinned pond fact and the new wheel count."
    )


async def test_namespace_dream_rebuilds_a_topic_with_new_memories(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await _topic(store, tenant, namespace_id)
    await _attach(store, tenant, namespace_id, topic["topic_id"], "pond inspection")
    base = MemoryBase(
        embedder=ScriptedEmbedder(),
        store=store,
        tenant_id=tenant,
        agent_id="writer",
        llm_client=GistLLM(),
    )
    report = await base.dream(namespace_id=namespace_id)
    assert report["topic_rebuilds"][0]["status"] == "published"
    page = await _page(store, tenant, namespace_id)
    assert page["gist"]["text"] == "The rover inspects the pond."
    assert page["gist_origin"] == "dream"
    assert page["rebuild_state"] == "idle"


async def test_search_surfaces_current_gist_and_hides_archived(store, tenant):
    namespace_id = await _namespace(store, tenant)
    await _topic(store, tenant, namespace_id)
    query = "pond inspection"
    current = "The rover inspects the pond."
    archived = "Old pond page."
    decoy = "scratch note about the pond"
    embedder = ScriptedEmbedder(
        {
            query: _unit(0),
            current: [0.2, 0.98] + [0.0] * (DIM - 2),
            archived: _unit(0),
            decoy: _unit(0),
        }
    )
    await store.set_topic_gist(
        tenant,
        namespace_id,
        "rover",
        archived,
        0,
        "writer",
        text_embedding=embedder.mapping[archived],
        origin="manual",
    )
    await store.set_topic_gist(
        tenant,
        namespace_id,
        "rover",
        current,
        1,
        "writer",
        text_embedding=embedder.mapping[current],
        origin="manual",
        salience=0.5,
    )
    await store.add_memory(
        tenant,
        "writer",
        _memory(decoy),
        {},
        namespace_id=namespace_id,
        salience=1.0,
        text_embedding=embedder.mapping[decoy],
    )
    query_rf = {
        "goals": [],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
        "field": None,
    }
    plain = await rank_candidates(
        store,
        tenant,
        query_rf,
        embedder,
        top_k=5,
        namespace_id=namespace_id,
        query_text=query,
        half_life_hours=None,
        apply_topic_gist_bonus=False,
    )
    boosted = await rank_candidates(
        store,
        tenant,
        query_rf,
        embedder,
        top_k=5,
        namespace_id=namespace_id,
        query_text=query,
        half_life_hours=None,
        apply_topic_gist_bonus=True,
    )

    async def texts(ranked):
        ids = [action_id for action_id, _score in ranked]
        rows = await store.get_action_subgraphs(tenant, ids)
        return [row["action_text"] for row in rows]

    plain_texts = await texts(plain)
    boosted_texts = await texts(boosted)
    assert archived not in plain_texts
    assert archived not in boosted_texts
    assert plain_texts[0] == decoy
    assert boosted_texts[0] == current
    plain_scores = dict(plain)
    boosted_scores = dict(boosted)
    gist_id = boosted[0][0]
    assert boosted_scores[gist_id] == pytest.approx(plain_scores[gist_id] + 0.35)
