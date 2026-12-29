"""Eight example notes: tags, links, dream supersession, rebuild.

Deterministic stand-ins for the model and the embedder. Postgres is used
only for the round trip that checks search, the map's live-row filter, and
that a rebuild keeps action ids.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from pesto_core.long_term._utils import (
    apply_valence_weight_cap,
    query_domain_weights,
)
from pesto_core.long_term.consolidation import DreamConfig, Dreamer
from pesto_core.long_term.consolidation.supersede import candidate_pairs
from pesto_core.long_term.links import linking_tags, pairs_from_shared_tags
from pesto_core.reference_frame.config import apply_constraints
from pesto_core.reference_frame.schemas import LINKING_DOMAINS, ReferenceFrame
from tests.store_backend import STORE_BACKENDS, open_test_store

FREEZE_OLD = "the hiring freeze is still in effect"
FREEZE_NEW = "the hiring freeze has been lifted"
NAME = "my name is Sam Rivera"
JOB = "I work as a nurse"
BROTHER = "my brother is named Theo"
CONCERT = "Theo went to a jazz show"
TACOS = "i love tacos"
SONG = "Blue in Green is my favorite song"

# Frames a careful extraction produces. "positive" is a feeling on tacos
# and the song, and is not a linking tag.
FRAMES = {
    NAME: {
        "goals": [],
        "entities": ["Sam Rivera"],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
        "field": "personal",
    },
    JOB: {
        "goals": [],
        "entities": ["nurse"],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
        "field": "work",
    },
    BROTHER: {
        "goals": [],
        "entities": ["Theo"],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
        "field": "social",
    },
    CONCERT: {
        "goals": [],
        "entities": ["Theo", "jazz show"],
        "emotional_valence": [],
        "temporal_scope": ["past"],
        "constraints": [],
        "field": "social",
    },
    TACOS: {
        "goals": [],
        "entities": ["tacos"],
        "emotional_valence": ["positive"],
        "temporal_scope": [],
        "constraints": [],
        "field": "personal",
    },
    SONG: {
        "goals": [],
        "entities": ["Blue in Green"],
        "emotional_valence": ["positive"],
        "temporal_scope": [],
        "constraints": [],
        "field": "personal",
    },
    FREEZE_OLD: {
        "goals": [],
        "entities": ["hiring freeze"],
        "emotional_valence": [],
        "temporal_scope": ["present"],
        "constraints": ["hiring freeze"],
        "field": "work",
    },
    FREEZE_NEW: {
        "goals": [],
        "entities": ["hiring freeze"],
        "emotional_valence": ["positive"],
        "temporal_scope": ["past"],
        "constraints": [],
        "field": "work",
    },
}

ORDER = [
    FREEZE_OLD,
    NAME,
    JOB,
    BROTHER,
    CONCERT,
    TACOS,
    SONG,
    FREEZE_NEW,
]


def test_linking_domains_exclude_valence_and_time():
    assert "emotional_valence" not in LINKING_DOMAINS
    assert "temporal_scope" not in LINKING_DOMAINS
    assert set(LINKING_DOMAINS) == {"goals", "entities", "constraints"}


def test_placeholder_and_instruction_echoes_are_dropped():
    cleaned = apply_constraints(
        {
            "goals": [
                "understand the sentiment of the statement",
                "identify any potential reference frame",
                "determine the field of application",
                "mention Theo",
                "express relationship status",
                "describe Theo",
                "positive",
            ],
            "entities": ["Theo", "none"],
            "emotional_valence": ["positive", "no specific constraints mentioned"],
            "temporal_scope": ["present", "maybe"],
            "constraints": ["no specific constraints mentioned", "hiring freeze"],
            "field": "social",
        }
    )
    assert cleaned["goals"] == []
    echoed = apply_constraints(
        {
            "goals": ["work", "be nervous"],
            "emotional_valence": ["nervous"],
            "field": "work",
        }
    )
    assert echoed["goals"] == []
    assert echoed["emotional_valence"] == ["nervous"]
    assert cleaned["entities"] == ["Theo"]
    assert cleaned["emotional_valence"] == ["positive"]
    assert cleaned["temporal_scope"] == ["present"]
    assert cleaned["constraints"] == ["hiring freeze"]
    assert cleaned["field"] == "social"


def test_shared_positive_does_not_link_and_a_shared_name_does():
    rows = [
        (index, linking_tags(FRAMES[text])) for index, text in enumerate(ORDER, start=1)
    ]
    by_text = {text: index for index, text in enumerate(ORDER, start=1)}
    pairs = set(pairs_from_shared_tags(rows))

    def linked(left: str, right: str) -> bool:
        pair = tuple(sorted((by_text[left], by_text[right])))
        return pair in pairs

    assert linked(BROTHER, CONCERT)
    assert linked(FREEZE_OLD, FREEZE_NEW)
    assert not linked(TACOS, BROTHER)
    assert not linked(TACOS, CONCERT)
    assert not linked(TACOS, FREEZE_OLD)
    assert not linked(TACOS, FREEZE_NEW)
    assert not linked(BROTHER, FREEZE_NEW)
    assert not linked(CONCERT, FREEZE_NEW)
    assert not linked(SONG, TACOS)
    # Feeling is on both tacos and the song, and on the lifted freeze.
    assert FRAMES[TACOS]["emotional_valence"] == ["positive"]
    assert FRAMES[FREEZE_NEW]["emotional_valence"] == ["positive"]


def test_valence_only_search_keeps_its_weight_and_mixed_queries_cap_it():
    feeling = apply_valence_weight_cap(
        query_domain_weights({"emotional_valence": ["positive"]})
    )
    assert feeling["emotional_valence"] == pytest.approx(1.0)
    mixed = apply_valence_weight_cap(
        query_domain_weights(
            {"entities": ["Theo", "jazz show"], "emotional_valence": ["positive"]}
        )
    )
    assert mixed["emotional_valence"] <= 0.15 + 1e-9
    assert mixed["entities"] > mixed["emotional_valence"]
    assert sum(mixed.values()) == pytest.approx(1.0)


def test_supersession_candidates_follow_created_at_and_ignore_positive():
    early = datetime(2026, 1, 1, tzinfo=UTC)
    late = datetime(2026, 1, 2, tzinfo=UTC)
    facts = [
        {"id": 1, "text": FREEZE_OLD, "created_at": early, "tags": ["hiring freeze"]},
        {"id": 2, "text": TACOS, "created_at": early, "tags": ["tacos", "positive"]},
        {"id": 3, "text": BROTHER, "created_at": early, "tags": ["Theo"]},
        {"id": 4, "text": CONCERT, "created_at": late, "tags": ["Theo"]},
        {
            "id": 5,
            "text": FREEZE_NEW,
            "created_at": late,
            "tags": ["hiring freeze", "positive"],
        },
        {"id": 6, "text": SONG, "created_at": late, "tags": ["positive"]},
    ]
    pairs = candidate_pairs(facts, limit=20)
    judged = {(item[0]["id"], item[1]["id"]) for item in pairs}
    assert (5, 1) in judged
    assert (4, 3) in judged
    assert len(candidate_pairs(facts, limit=1)) == 1
    assert all(2 not in pair and 6 not in pair for pair in judged)


class _Store:
    """Just enough of MemoryStore for one dream pass."""

    def __init__(self, facts):
        self.facts = facts
        self.archived: set[int] = set()
        self.relations: list[tuple] = []
        self.actions = {fact["id"]: {"archived": None} for fact in facts}
        self.dream_runs: dict = {}

    async def list_supersession_facts(self, tenant_id, **kwargs):
        return [fact for fact in self.facts if fact["id"] not in self.archived]

    async def add_relation(
        self, tenant_id, newer, older, relation_type, agent_id, **_extra
    ):
        self.relations.append((newer, older, relation_type))
        return {"created": True}

    async def archive_actions(self, tenant_id, action_ids, **_extra):
        count = 0
        for action_id in action_ids:
            fact = next(item for item in self.facts if item["id"] == action_id)
            if fact.get("pinned"):
                continue
            if action_id not in self.archived:
                self.archived.add(action_id)
                self.actions[action_id]["archived"] = True
                count += 1
        return count

    async def start_dream_run(self, tenant_id, run_id, **kwargs):
        self.dream_runs[run_id] = {"status": "running"}
        return True

    async def clear_pending_gists(self, tenant_id, run_id):
        return None

    async def finish_dream_run(self, tenant_id, run_id, *, status, report=None):
        self.dream_runs[run_id]["status"] = status

    async def get_consolidation_candidates(self, *args, **kwargs):
        return []

    async def list_action_ids(self, *args, **kwargs):
        return [fact["id"] for fact in self.facts if fact["id"] not in self.archived]


class _Judge:
    async def generate(self, prompt, **kwargs):
        if prompt.rstrip().endswith("RELATED (YES/NO):"):
            return "NO"
        if (
            "hiring freeze is still in effect" in prompt
            and "hiring freeze has been lifted" in prompt
        ):
            return json.dumps({"update": True})
        if "OLDER MEMORY:" in prompt:
            return json.dumps({"update": False})
        return "NO"


async def _dream(facts):
    store = _Store(facts)
    dreamer = Dreamer(
        store,
        None,
        _Judge(),
        "tenant",
        agent_id="default",
        rf_generator=None,
        persist_gist=None,
        config=DreamConfig(rem_enabled=False, supersession_max_pairs=20),
    )
    report = await dreamer.dream()
    return store, report


def _facts():
    start = datetime(2026, 5, 1, tzinfo=UTC)
    rows = []
    for index, text in enumerate(ORDER):
        rows.append(
            {
                "id": index + 1,
                "text": text,
                "created_at": start + timedelta(minutes=index),
                "pinned": False,
                "tags": sorted(linking_tags(FRAMES[text])),
            }
        )
    return rows


async def test_dream_supersedes_the_older_freeze_and_leaves_pizza():
    facts = _facts()
    by_text = {fact["text"]: fact["id"] for fact in facts}
    store, report = await _dream(facts)
    older = by_text[FREEZE_OLD]
    newer = by_text[FREEZE_NEW]
    assert older in store.archived
    assert newer not in store.archived
    assert (newer, older, "supersedes") in store.relations
    assert report.memories_superseded == 1
    assert by_text[TACOS] not in store.archived
    assert by_text[BROTHER] not in store.archived
    assert older not in await store.list_action_ids()
    assert newer in await store.list_action_ids()


async def test_unparseable_verdict_does_not_archive():
    class _Garbage:
        async def generate(self, prompt, **kwargs):
            if "OLDER MEMORY:" in prompt:
                return "NO"
            return "not json"

    facts = _facts()
    store = _Store(facts)
    dreamer = Dreamer(
        store,
        None,
        _Garbage(),
        "tenant",
        agent_id="default",
        rf_generator=None,
        persist_gist=None,
        config=DreamConfig(rem_enabled=False, supersession_max_pairs=20),
    )
    report = await dreamer.dream()
    assert store.archived == set()
    assert store.relations == []
    assert report.memories_superseded == 0
    assert report.supersession_pairs_judged > 0


async def test_dream_reports_a_pinned_older_note_and_does_not_archive_it():
    facts = _facts()
    for fact in facts:
        if fact["text"] == FREEZE_OLD:
            fact["pinned"] = True
    store, report = await _dream(facts)
    older = next(fact["id"] for fact in facts if fact["text"] == FREEZE_OLD)
    assert older not in store.archived
    assert report.memories_superseded == 0
    assert report.supersessions_pinned == 1
    assert report.supersessions[0].pinned is True
    assert report.supersessions[0].archived is False


class _BatchStore:
    def __init__(self):
        self.calls = []

    async def list_rederive_batch(self, tenant_id, **kwargs):
        if kwargs["after_id"] >= 4:
            return []
        return [
            {"id": 3, "text": TACOS, "created_at": datetime(2026, 5, 1, tzinfo=UTC)},
            {"id": 4, "text": SONG, "created_at": datetime(2026, 5, 2, tzinfo=UTC)},
        ]

    async def replace_memory_frame(self, tenant_id, action_id, embeddings, **kwargs):
        self.calls.append(action_id)
        return True

    async def rebuild_scope_links(self, tenant_id, **kwargs):
        return 1


class _FrameModel:
    async def generate(self, prompt, **kwargs):
        text = prompt.rsplit("Statement:", 1)[-1].strip()
        return json.dumps(FRAMES[text])


class _Embedder:
    async def embed_batch(self, texts):
        return [[float(len(text)), 0.0, 0.0] for text in texts]


async def test_rederive_refreshes_frames_and_keeps_the_action_id():
    from pesto_core.long_term.rederive import rederive_batch

    store = _BatchStore()
    report = await rederive_batch(
        store,
        _Embedder(),
        _FrameModel(),
        "tenant",
        agent_id="default",
        after_id=0,
        limit=25,
    )
    assert report["refreshed_ids"] == [3, 4]
    assert report["processed"] == 2
    assert store.calls == [3, 4]
    assert report["done"] is True


DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest.fixture
def tenant():
    return f"quality_{uuid.uuid4().hex[:12]}"


class _PipelineModel:
    async def generate(self, prompt, **kwargs):
        if prompt.rstrip().endswith("RELATED (YES/NO):"):
            return "NO"
        if prompt.rstrip().endswith("QUERIES:"):
            return ""
        if "OLDER MEMORY:" in prompt:
            both = (
                "hiring freeze is still in effect" in prompt
                and "hiring freeze has been lifted" in prompt
            )
            return json.dumps({"update": both})
        text = prompt.rsplit("Statement:", 1)[-1].strip()
        frame = FRAMES.get(text)
        if frame is None:
            return "not json"
        return json.dumps(frame)


class _VectorEmbedder:
    """One axis per distinct string so resolution cannot snap unrelated tags."""

    def __init__(self):
        self._axis: dict[str, int] = {}

    async def embed_batch(self, texts):
        vectors = []
        for text in texts:
            if text not in self._axis:
                self._axis[text] = len(self._axis)
            vector = [0.0] * 384
            vector[self._axis[text] % 384] = 1.0
            vectors.append(vector)
        return vectors


@pytest.mark.parametrize("backend", STORE_BACKENDS)
async def test_eight_memories_round_trip_on_postgres(tenant, backend, tmp_path):
    from sqlalchemy import text

    from pesto_core.long_term.rederive import rederive_batch
    from pesto_core.memory_base import MemoryBase

    store = await open_test_store(backend, tmp_path)
    try:
        base = MemoryBase(
            _VectorEmbedder(),
            store=store,
            tenant_id=tenant,
            agent_id="default",
            llm_client=_PipelineModel(),
        )
        for sentence in ORDER:
            await base.add(sentence)
        await base.flush()

        ids = await store.list_action_ids(tenant, agent_id="default")
        assert len(ids) == 8
        subgraphs = await store.get_action_subgraphs(tenant, ids)
        by_text = {row["action_text"]: row for row in subgraphs}
        created = {}
        async with store._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, action_text, created_at FROM actions "
                        "WHERE tenant_id = :t"
                    ),
                    {"t": tenant},
                )
            ).fetchall()
        for action_id, action_text, created_at in rows:
            created[action_id] = created_at
            by_text[action_text]["created_at"] = created_at

        links = await store.get_linked_action_ids(tenant, ids, agent_id="default")

        def edge(left: str, right: str) -> bool:
            left_id = by_text[left]["id"]
            right_id = by_text[right]["id"]
            return right_id in links.get(left_id, [])

        assert edge(BROTHER, CONCERT)
        assert edge(FREEZE_OLD, FREEZE_NEW)
        assert not edge(TACOS, BROTHER)
        assert not edge(TACOS, CONCERT)
        assert not edge(TACOS, FREEZE_OLD)
        assert not edge(TACOS, FREEZE_NEW)
        assert not edge(SONG, BROTHER)
        assert "positive" in by_text[TACOS]["emotional_valence"]
        assert "understand the sentiment" not in " ".join(
            by_text[SONG]["goals"] + by_text[SONG]["constraints"]
        )

        # Make the saved order explicit even if the clock did not tick.
        async with store._engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE actions SET created_at = created_at - interval '2 hours' "
                    "WHERE id = :id"
                ),
                {"id": by_text[FREEZE_OLD]["id"]},
            )

        report = await base.dream(config=DreamConfig(rem_enabled=False))
        assert report["memories_superseded"] == 1
        live = await store.list_recent_actions(tenant, top_k=20, agent_id="default")
        live_ids = {row[0] for row in live}
        assert by_text[FREEZE_OLD]["id"] not in live_ids
        assert by_text[FREEZE_NEW]["id"] in live_ids

        query_frame = ReferenceFrame(entities=["hiring freeze"], field="work")
        results = await base.retrieve(
            "hiring freeze",
            top_k=10,
            query_reference_frame=query_frame,
        )
        assert FREEZE_OLD not in results
        assert FREEZE_NEW in results

        neighbors = await store.get_linked_action_ids(
            tenant, [by_text[FREEZE_NEW]["id"]], agent_id="default"
        )
        assert by_text[FREEZE_OLD]["id"] not in neighbors.get(
            by_text[FREEZE_NEW]["id"], []
        )

        async with store._engine.connect() as conn:
            relation = (
                await conn.execute(
                    text(
                        "SELECT relation_type FROM memory_relations "
                        "WHERE from_action_id = :new AND to_action_id = :old"
                    ),
                    {
                        "new": by_text[FREEZE_NEW]["id"],
                        "old": by_text[FREEZE_OLD]["id"],
                    },
                )
            ).scalar()
        assert relation == "supersedes"

        pizza_id = by_text[TACOS]["id"]
        async with store._engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO action_goals (action_id, value) "
                    "VALUES (:id, 'positive')"
                ),
                {"id": pizza_id},
            )
        before_ids = await store.list_action_ids(tenant, agent_id="default")
        refreshed = await rederive_batch(
            store,
            _VectorEmbedder(),
            _PipelineModel(),
            tenant,
            agent_id="default",
            limit=25,
        )
        assert pizza_id in refreshed["refreshed_ids"]
        after_ids = await store.list_action_ids(tenant, agent_id="default")
        assert set(before_ids) == set(after_ids)
        async with store._engine.connect() as conn:
            still = (
                await conn.execute(
                    text(
                        "SELECT id, action_text, created_at FROM actions "
                        "WHERE tenant_id = :t AND archived_at IS NULL"
                    ),
                    {"t": tenant},
                )
            ).fetchall()
        for action_id, action_text, created_at in still:
            if action_id == by_text[FREEZE_OLD]["id"]:
                continue
            assert created[action_id] == created_at or action_id != pizza_id
            if action_id == pizza_id:
                assert action_text == TACOS
                assert created_at == created[pizza_id]
        again = await store.get_action_subgraphs(tenant, [pizza_id])
        assert "positive" not in again[0]["goals"]
        assert "tacos" in again[0]["entities"]
    finally:
        await store.close()
