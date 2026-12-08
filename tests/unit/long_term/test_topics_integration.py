"""Topics, gist versions, pins, and typed relations against Postgres.

No language model. Memories that need the inbox use a supplied reference
frame so the worker does not generate one. Dream uses the same injected
fake LLM as the consolidation integration tests.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select, text

from pesto_core.embed import LocalEmbedder
from pesto_core.long_term.consolidation import DreamConfig, Dreamer
from pesto_core.long_term.consolidation.janitor import clean_stale_dream_runs
from pesto_core.long_term.consolidation.persist import store_gist
from pesto_core.long_term.salience import memory_strength
from pesto_core.long_term.schema import actions, dream_runs
from pesto_core.long_term.topics import TopicError
from pesto_core.memory_base import MemoryBase
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest.fixture(scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as opened:
        yield opened


@pytest.fixture
def tenant():
    return f"topics_{uuid.uuid4().hex[:12]}"


def _memory(text_: str, goal: str = "inspect the pond") -> Memory:
    return Memory(
        action=text_,
        reference_frame=ReferenceFrame(
            goals=[goal],
            entities=["rover"],
            emotional_valence=[],
            temporal_scope=[],
            field="work",
        ),
    )


async def _namespace(store, tenant: str, *agents: str) -> str:
    created = await store.create_namespace_with_agents(
        tenant,
        f"wiki-{uuid.uuid4().hex[:8]}",
        "grant",
        "grant",
        list(agents) or ["default"],
    )
    return created["namespace_id"]


async def _backdate(store, action_id: int, hours: float) -> None:
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE actions SET created_at = :ts, last_retrieved_at = NULL "
                "WHERE id = :id"
            ),
            {"ts": datetime.now(UTC) - timedelta(hours=hours), "id": action_id},
        )


async def _archived(store, action_id: int):
    async with store._engine.connect() as conn:
        return (
            await conn.execute(
                select(actions.c.archived_at, actions.c.pinned_at).where(
                    actions.c.id == action_id
                )
            )
        ).one()


class _FakeLLM:
    async def generate(self, prompt: str, **_kwargs: object) -> str:
        stripped = prompt.rstrip()
        if stripped.endswith("RELATED (YES/NO):"):
            return "NO"
        if stripped.endswith("QUERIES:"):
            return ""
        return "a consolidated gist about the cluster"


async def _rf_gen(_text: str) -> ReferenceFrame:
    return ReferenceFrame(goals=["rare shared integration goal"])


async def test_create_rename_and_inbox_attach(store, tenant):
    namespace_id = await _namespace(store, tenant, "writer")
    created = await store.create_topic(
        tenant, namespace_id, "entities/rover", "writer", title="Rover"
    )
    assert created["slug"] == "entities/rover"
    assert created["gist_revision"] == 0
    assert created["pinned"] is False

    renamed = await store.update_topic(
        tenant, namespace_id, "entities/rover", new_slug="rover"
    )
    assert renamed["topic_id"] == created["topic_id"]
    assert renamed["slug"] == "rover"
    assert await store.get_topic(tenant, namespace_id, "entities/rover") is None

    base = MemoryBase(
        embedder=LocalEmbedder(),
        store=store,
        tenant_id=tenant,
        agent_id="writer",
    )
    await base.add(
        "the rover inspects the pond",
        reference_frame=ReferenceFrame(goals=["inspect the pond"], entities=["rover"]),
        namespace_id=namespace_id,
        topic_id=created["topic_id"],
        source="add_memory",
    )
    await base.flush()

    page = await store.get_topic(tenant, namespace_id, "rover")
    assert page is not None
    assert [item["text"] for item in page["evidence"]] == [
        "the rover inspects the pond"
    ]
    assert page["evidence"][0]["agent_id"] == "writer"
    assert page["gist"] is None


async def test_gist_versions_cas_and_sources_stay(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await store.create_topic(tenant, namespace_id, "rover", "default")
    source = await store.add_memory(
        tenant,
        "default",
        _memory("the wheels are yellow"),
        {},
        namespace_id=namespace_id,
        topic_id=topic["topic_id"],
    )
    source_id = source["action_id"]

    first = await store.set_topic_gist(
        tenant, namespace_id, "rover", "Yellow wheels.", 0, "default"
    )
    assert first["gist_revision"] == 1
    assert first["gist"]["text"] == "Yellow wheels."
    assert first["gist"]["pinned"] is True
    assert first["gist"]["provenance"]["source_id"] == "wiki:rover"
    assert first["evidence"][0]["action_id"] == source_id
    first_gist = first["gist"]["action_id"]

    with pytest.raises(TopicError) as conflict:
        await store.set_topic_gist(
            tenant, namespace_id, "rover", "silent overwrite", 0, "default"
        )
    assert conflict.value.status_code == 409
    assert conflict.value.gist_revision == 1
    unchanged = await store.get_topic(tenant, namespace_id, "rover")
    assert unchanged["gist"]["text"] == "Yellow wheels."
    assert len(unchanged["versions"]) == 1

    second = await store.set_topic_gist(
        tenant, namespace_id, "rover", "Wheels were repainted blue.", 1, "editor"
    )
    assert second["gist_revision"] == 2
    assert second["gist"]["text"] == "Wheels were repainted blue."
    assert [version["revision"] for version in second["versions"]] == [1, 2]
    assert second["versions"][0]["text"] == "Yellow wheels."
    assert second["versions"][0]["superseded_at"] is not None
    assert second["versions"][1]["superseded_at"] is None
    assert second["evidence"][0]["action_id"] == source_id
    assert second["evidence"][0]["archived"] is False

    old_archived, old_pinned = await _archived(store, first_gist)
    assert old_archived is not None
    assert old_pinned is None
    assert await store.delete_memory(tenant, first_gist) is False
    still = await store.get_action_subgraphs(tenant, [first_gist, source_id])
    texts = {row["id"]: row["action_text"] for row in still}
    assert texts[first_gist] == "Yellow wheels."
    assert texts[source_id] == "the wheels are yellow"


async def test_concurrent_gist_writes_one_wins(store, tenant):
    namespace_id = await _namespace(store, tenant)
    await store.create_topic(tenant, namespace_id, "rover", "default")

    async def publish(text_: str):
        try:
            page = await store.set_topic_gist(
                tenant, namespace_id, "rover", text_, 0, "default"
            )
            return ("ok", page)
        except TopicError as exc:
            return ("conflict", exc)

    outcomes = await asyncio.gather(publish("one"), publish("two"))
    kinds = sorted(kind for kind, _ in outcomes)
    assert kinds == ["conflict", "ok"]
    winner = next(page for kind, page in outcomes if kind == "ok")
    loser = next(exc for kind, exc in outcomes if kind == "conflict")
    assert loser.gist_revision == 1
    page = await store.get_topic(tenant, namespace_id, "rover")
    assert page["gist_revision"] == 1
    assert len(page["versions"]) == 1
    assert page["gist"]["text"] == winner["gist"]["text"]
    assert page["gist"]["text"] in {"one", "two"}


async def test_typed_relations_are_noted_and_untyped_links_remain(store, tenant):
    namespace_id = await _namespace(store, tenant)
    topic = await store.create_topic(tenant, namespace_id, "rover", "default")
    older = await store.add_memory(
        tenant,
        "default",
        _memory("wheels are yellow"),
        {},
        namespace_id=namespace_id,
        topic_id=topic["topic_id"],
    )
    newer = await store.add_memory(
        tenant,
        "default",
        _memory("wheels are blue"),
        {},
        namespace_id=namespace_id,
        topic_id=topic["topic_id"],
    )
    await store.add_link(tenant, older["action_id"], newer["action_id"])
    neighbors = await store.get_linked_action_ids(
        tenant, [older["action_id"]], namespace_id=namespace_id
    )
    assert newer["action_id"] in neighbors[older["action_id"]]

    await store.add_relation(
        tenant, newer["action_id"], older["action_id"], "supersedes", "default"
    )
    await store.add_relation(
        tenant, newer["action_id"], older["action_id"], "contradicts", "default"
    )
    again = await store.add_relation(
        tenant, newer["action_id"], older["action_id"], "supersedes", "default"
    )
    assert again["created"] is False

    page = await store.get_topic(tenant, namespace_id, "rover")
    by_id = {item["action_id"]: item for item in page["evidence"]}
    assert by_id[older["action_id"]]["superseded"] is True
    assert by_id[older["action_id"]]["contradicted"] is True
    assert by_id[newer["action_id"]]["superseded"] is False
    assert by_id[newer["action_id"]]["contradicted"] is True
    typed = {
        (edge["type"], edge["direction"], edge["other_action_id"])
        for edge in by_id[older["action_id"]]["relations"]
    }
    assert typed == {
        ("contradicts", "incoming", newer["action_id"]),
        ("supersedes", "incoming", newer["action_id"]),
    }
    # The untyped action_links edge is not reported as a typed relation.
    assert {edge[0] for edge in typed} <= {"supersedes", "contradicts"}


async def test_list_topics_is_ordered_by_slug(store, tenant):
    namespace_id = await _namespace(store, tenant)
    await store.create_topic(tenant, namespace_id, "zeta", "default")
    await store.create_topic(tenant, namespace_id, "alpha", "default")
    listed = await store.list_topics(tenant, namespace_id)
    assert [row["slug"] for row in listed] == ["alpha", "zeta"]


async def test_pinned_memory_survives_decay_archive_janitor_and_dream(store, tenant):
    base = MemoryBase(embedder=LocalEmbedder(), store=store, tenant_id=tenant)
    rf = ReferenceFrame(goals=["rare shared integration goal"])
    await base.add("pinned fact about the rare shared integration goal", rf)
    await base.add("first weak memory about the rare shared integration goal", rf)
    await base.add("second weak memory about the rare shared integration goal", rf)
    await base.flush()
    pinned_id, weak_a, weak_b = sorted(
        await store.list_action_ids(tenant, agent_id="default")
    )
    assert await store.set_memory_pinned(tenant, pinned_id, True) is True
    for action_id in (pinned_id, weak_a, weak_b):
        await _backdate(store, action_id, 168 * 4)

    meta = await store.get_action_metadata(tenant, [pinned_id, weak_a])
    p_sal, p_rc, p_created, p_last, p_replayed, _p_conf, p_pinned = meta[pinned_id]
    f_sal, f_rc, f_created, f_last, f_replayed, _f_conf, f_pinned = meta[weak_a]
    pinned_strength = memory_strength(
        p_sal, p_rc, p_created, p_last, replayed_at=p_replayed, pinned=p_pinned
    )
    faded_strength = memory_strength(
        f_sal, f_rc, f_created, f_last, replayed_at=f_replayed, pinned=f_pinned
    )
    assert p_pinned is True
    assert f_pinned is False
    assert pinned_strength > faded_strength
    assert pinned_strength == pytest.approx(
        memory_strength(p_sal, p_rc, datetime.now(UTC))
    )

    candidates = await store.get_consolidation_candidates(tenant, agent_id="default")
    candidate_ids = {row[0] for row in candidates}
    assert pinned_id not in candidate_ids
    assert {weak_a, weak_b} <= candidate_ids

    assert await store.archive_actions(tenant, [pinned_id, weak_a]) == 1
    pinned_state, weak_state = (
        await _archived(store, pinned_id),
        await _archived(store, weak_a),
    )
    assert pinned_state[0] is None
    assert weak_state[0] is not None
    # Put the archived sibling back so the dream cluster still has two live members.
    async with store._engine.begin() as conn:
        await conn.execute(
            text("UPDATE actions SET archived_at = NULL WHERE id = :id"),
            {"id": weak_a},
        )

    assert await store.demote_cluster(
        tenant, weak_b, [pinned_id, weak_a], run_id="pin-guard"
    ) == (0, 0)
    assert (await _archived(store, pinned_id))[0] is None
    assert (await _archived(store, weak_a))[0] is None

    plain = await store.add_memory(tenant, "default", _memory("orphan gist"), {})
    plain_id = plain["action_id"]
    async with store._engine.begin() as conn:
        await conn.execute(
            insert(dream_runs).values(
                run_id=str(uuid.uuid4()),
                tenant_id=tenant,
                agent_id="default",
                status="failed",
                pending_gist_ids=[pinned_id, plain_id],
            )
        )
    report = await clean_stale_dream_runs(store, tenant)
    assert report.orphan_gists_deleted == 1
    assert await store.get_action_subgraphs(tenant, [pinned_id])
    assert await store.get_action_subgraphs(tenant, [plain_id]) == []

    query_rf = {
        "goals": ["rare shared integration goal"],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "field": "work",
    }
    await base.retrieve(
        "rare shared integration goal", top_k=3, query_reference_frame=query_rf
    )
    # Retrieval refreshes the decay basis. Push the weak pair back; the pin
    # must survive even if it was rehearsed.
    await _backdate(store, weak_a, 168 * 4)
    await _backdate(store, weak_b, 168 * 4)

    async def _persist_gist(
        gist_text, rf_out, salience, *, namespace_id, agent_id, provenance=None
    ):
        return await store_gist(
            store,
            LocalEmbedder(),
            tenant,
            Memory(action=gist_text, reference_frame=rf_out, provenance=provenance),
            salience,
            agent_id=agent_id,
            namespace_id=namespace_id,
        )

    dreamer = Dreamer(
        store,
        LocalEmbedder(),
        _FakeLLM(),
        tenant,
        agent_id="default",
        rf_generator=_rf_gen,
        persist_gist=_persist_gist,
        config=DreamConfig(gate_top_k=5, gate_min_pass_ratio=0.1),
    )
    dream_report = await dreamer.dream()
    live = set(await store.list_action_ids(tenant, agent_id="default"))
    assert pinned_id in live
    assert (await _archived(store, pinned_id))[0] is None
    assert dream_report.memories_demoted >= 2
    assert weak_a not in live
    assert weak_b not in live

    assert await store.set_memory_pinned(tenant, pinned_id, False) is True
    assert await store.archive_actions(tenant, [pinned_id]) == 1
    assert (await _archived(store, pinned_id))[0] is not None


async def test_topic_pin_protects_current_gist_after_memory_unpin(store, tenant):
    namespace_id = await _namespace(store, tenant)
    await store.create_topic(tenant, namespace_id, "schema", "default")
    page = await store.set_topic_gist(
        tenant, namespace_id, "schema", "Do not forget this page.", 0, "default"
    )
    gist_id = page["gist"]["action_id"]
    assert await store.set_memory_pinned(tenant, gist_id, False) is True
    assert (await store.get_action_metadata(tenant, [gist_id]))[gist_id][6] is False

    await store.set_topic_pinned(tenant, namespace_id, "schema", True)
    assert (await store.get_action_metadata(tenant, [gist_id]))[gist_id][6] is True
    assert await store.archive_actions(tenant, [gist_id]) == 0
    assert await store.delete_memory_if_underived(tenant, gist_id) is False
    assert (await _archived(store, gist_id))[0] is None

    await store.set_topic_pinned(tenant, namespace_id, "schema", False)
    assert (await store.get_action_metadata(tenant, [gist_id]))[gist_id][6] is False
    assert await store.archive_actions(tenant, [gist_id]) == 1


async def test_topic_lookup_is_tenant_scoped(store, tenant):
    namespace_id = await _namespace(store, tenant)
    await store.create_topic(tenant, namespace_id, "rover", "default")
    other = f"topics_{uuid.uuid4().hex[:12]}"
    assert await store.get_topic(other, namespace_id, "rover") is None
    assert await store.list_topics(other, namespace_id) == []
