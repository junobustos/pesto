"""Unit tests for PostgresMemoryStore. Skip if DATABASE_URL unset."""

import os

import pytest
import pytest_asyncio

from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as s:
        yield s


@pytest.fixture
def tenant():
    import uuid

    return f"test_tenant_{uuid.uuid4().hex[:8]}"


async def test_add_memory_and_get_action_subgraphs(store, tenant):
    memory = Memory(
        action="I want to find a new job in tech.",
        reference_frame=ReferenceFrame(
            goals=["find job", "career"],
            entities=["tech"],
            emotional_valence=["hopeful"],
            temporal_scope=["future"],
            field="work",
        ),
    )
    vec = [0.1] * 384
    value_embeddings_by_domain = {
        "goals": [("find job", vec), ("career", vec)],
        "entities": [("tech", vec)],
        "emotional_valence": [("hopeful", vec)],
        "temporal_scope": [("future", vec)],
    }
    await store.add_memory(tenant, "default", memory, value_embeddings_by_domain)
    action_ids = await store.filter_by_field(tenant, "work")
    assert len(action_ids) == 1
    subgraphs = await store.get_action_subgraphs(tenant, action_ids)
    assert len(subgraphs) == 1
    assert subgraphs[0]["action_text"] == "I want to find a new job in tech."
    assert subgraphs[0]["field"] == "work"
    assert "find job" in subgraphs[0]["goals"]
    assert "tech" in subgraphs[0]["entities"]


async def test_activate_by_domain_returns_action_scores(store, tenant):
    memory = Memory(
        action="Learn Python programming.",
        reference_frame=ReferenceFrame(
            goals=["learn", "programming"],
            entities=["Python"],
            emotional_valence=[],
            temporal_scope=["future"],
            field="work",
        ),
    )
    vec = [0.2] * 384
    value_embeddings_by_domain = {
        "goals": [("learn", vec), ("programming", vec)],
        "entities": [("Python", vec)],
        "emotional_valence": [],
        "temporal_scope": [("future", vec)],
    }
    await store.add_memory(tenant, "default", memory, value_embeddings_by_domain)
    query_vec = [0.2] * 384
    results = await store.activate_by_domain(tenant, "goals", query_vec, top_k=5)
    assert len(results) >= 1
    action_id, score = results[0]
    assert isinstance(action_id, int)
    assert 0 <= score <= 1


async def test_filter_by_field(store, tenant):
    memory = Memory(
        action="Personal hobby.",
        reference_frame=ReferenceFrame(
            goals=[],
            entities=[],
            emotional_valence=[],
            temporal_scope=[],
            field="personal",
        ),
    )
    await store.add_memory(tenant, "default", memory, {})
    ids = await store.filter_by_field(tenant, "personal")
    assert len(ids) >= 1
    ids_work = await store.filter_by_field(tenant, "work")
    assert all(aid not in ids_work for aid in ids)


async def test_delete_memory(store, tenant):
    memory = Memory(
        action="To be deleted.",
        reference_frame=ReferenceFrame(field="social"),
    )
    await store.add_memory(tenant, "default", memory, {})
    ids = await store.filter_by_field(tenant, "social")
    assert len(ids) >= 1
    action_id = ids[-1]
    await store.delete_memory(tenant, action_id)
    sub = await store.get_action_subgraphs(tenant, [action_id])
    assert len(sub) == 0


async def test_lookup_api_key_found(store, tenant):
    import hashlib
    import uuid

    from sqlalchemy import insert, text

    from pesto_core.long_term.schema import api_keys

    key_hash = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        await conn.execute(
            insert(api_keys).values(key_hash=key_hash, tenant_id=tenant, label="test")
        )

    result = await store.lookup_api_key(key_hash)
    assert result is not None
    assert result[0] == tenant
    assert result[3] is None


async def test_lookup_api_key_not_found(store):
    import hashlib

    unknown_hash = hashlib.sha256(b"nonexistent_key").hexdigest()
    result = await store.lookup_api_key(unknown_hash)
    assert result is None


async def test_partial_and_marker_links_survive_insert_and_rebuild(store, tenant):
    """A shorter food tag links on insert, and refresh rebuilds the same pairs.

    Stopwords, a longer phrase around the work marker, and a preference do
    not join the work or identity clusters.
    """
    vec = [0.3] * 384

    async def add(text: str, field: str, entities: list[str]) -> None:
        memory = Memory(
            action=text,
            reference_frame=ReferenceFrame(entities=entities, field=field),
        )
        await store.add_memory(
            tenant,
            "linker",
            memory,
            {"entities": [(entity, vec) for entity in entities]},
        )

    await add("I love mushroom risotto", "personal", ["mushroom risotto"])
    await add("Omar hates risotto", "social", ["Omar", "risotto"])
    await add("a stopword note", "personal", ["the"])
    await add("another stopword note", "personal", ["the market"])
    await add("a job offer arrived", "personal", ["job offer"])
    await add("publishing freeze", "work", ["publishing freeze", "job"])
    await add("I am a cartographer", "work", ["cartographer", "identity", "job"])
    await add("My name is Lina Cho", "personal", ["Lina Cho", "identity"])
    await add("I love pizza", "personal", ["pizza"])

    rows = await store.list_recent_actions(tenant, top_k=20, agent_id="linker")
    by_text = {row[1]: row[0] for row in rows}
    ids = list(by_text.values())

    def linked(snapshot: dict, left: str, right: str) -> bool:
        return by_text[right] in snapshot.get(by_text[left], [])

    links = await store.get_linked_action_ids(tenant, ids, agent_id="linker")
    assert linked(links, "I love mushroom risotto", "Omar hates risotto")
    assert not linked(links, "a stopword note", "another stopword note")
    assert not linked(links, "a job offer arrived", "publishing freeze")
    assert linked(links, "publishing freeze", "I am a cartographer")
    assert linked(links, "My name is Lina Cho", "I am a cartographer")
    assert not linked(links, "My name is Lina Cho", "publishing freeze")
    assert not linked(links, "My name is Lina Cho", "I love pizza")
    assert not linked(links, "I love pizza", "publishing freeze")
    assert not linked(links, "I love pizza", "I love mushroom risotto")

    assert await store.rebuild_scope_links(tenant, agent_id="linker") >= 3
    rebuilt = await store.get_linked_action_ids(tenant, ids, agent_id="linker")
    assert linked(rebuilt, "I love mushroom risotto", "Omar hates risotto")
    assert linked(rebuilt, "publishing freeze", "I am a cartographer")
    assert linked(rebuilt, "My name is Lina Cho", "I am a cartographer")
    assert not linked(rebuilt, "a stopword note", "another stopword note")
    assert not linked(rebuilt, "My name is Lina Cho", "publishing freeze")
    assert not linked(rebuilt, "a job offer arrived", "I am a cartographer")


async def test_multi_tenant_isolation(store, tenant):
    other_tenant = f"{tenant}_other"
    memory = Memory(
        action="Only in my tenant.",
        reference_frame=ReferenceFrame(field="work"),
    )
    await store.add_memory(tenant, "default", memory, {})
    ids_other = await store.filter_by_field(other_tenant, "work")
    ids_my = await store.filter_by_field(tenant, "work")
    assert len(ids_my) >= 1
    assert set(ids_other) & set(ids_my) == set()
