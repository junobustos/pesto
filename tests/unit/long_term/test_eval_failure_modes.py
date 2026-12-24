"""The nine stable eval failure modes, as unit checks on the fixes.

Sentences are fictional. The cases themselves stay in evals/cases/.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from pesto_core.long_term.activation_retrieval import retrieve_by_activation
from pesto_core.long_term.consolidation.supersede import candidate_pairs
from pesto_core.long_term.links import linking_tags, shares_any_tag, tags_share
from pesto_core.long_term.relevance import hit_is_supported, query_seeks_past
from pesto_core.long_term.stance import (
    inferred_provenance,
    is_chitchat,
    is_hearsay,
    is_sarcasm,
    may_link,
    memory_answers_query,
)
from pesto_core.reference_frame.markers import annotate_frame


class _Embedder:
    async def embed_batch(self, texts: list[str]):
        return [[0.1] * 8 for _ in texts]


def _store(rows: dict[int, dict], domain_hits: list[tuple[int, float]], text_hits):
    store = MagicMock()
    store.activate_by_domain = AsyncMock(return_value=domain_hits)
    store.activate_by_text = AsyncMock(return_value=text_hits)
    store.get_action_metadata = AsyncMock(return_value={})
    store.get_linked_action_ids = AsyncMock(return_value={})
    store.record_retrievals = AsyncMock()
    store.log_query = AsyncMock()

    async def subgraphs(tenant_id, action_ids):
        return [rows[aid] for aid in action_ids if aid in rows]

    store.get_action_subgraphs = AsyncMock(side_effect=subgraphs)
    return store


def test_abstain_drops_an_unrelated_neighbor():
    assert not hit_is_supported(
        query_text="What color is Mira's bicycle?",
        memory_text="The harbor bell rings at noon.",
        text_score=0.10,
        domain_scores={"entities": 0.12},
    )
    assert not hit_is_supported(
        query_text="Does Mira have a sibling named Tavo?",
        memory_text="Monday soup in the galley is lentil.",
        text_score=0.22,
        domain_scores={"entities": 0.18},
    )


def test_age_and_occupation_still_match_first_person_notes():
    assert hit_is_supported(
        query_text="How old is Mira?",
        memory_text="I am 41 years old.",
        text_score=0.14,
        domain_scores={},
    )
    assert hit_is_supported(
        query_text="What is Mira's occupation?",
        memory_text="I am a cartographer.",
        text_score=0.19,
        domain_scores={},
    )


def test_chitchat_and_sarcasm_are_not_facts():
    chat = "haha yeah the weather on the pier was nice today"
    joke = "Oh sure, the deploy window is definitely midnight, said no one on the crew."
    fact = "The chart-room deadline for the tide tables is Friday."
    assert is_chitchat(chat)
    assert is_sarcasm(joke)
    assert inferred_provenance(chat)["source_type"] == "inferred"
    assert inferred_provenance(joke)["source_type"] == "inferred"
    assert not memory_answers_query(chat, "When are the tide tables due?")
    assert not memory_answers_query(joke, "When is the Project Lark deploy window?")
    assert memory_answers_query(joke, "What joke did the crew make about midnight?")
    assert memory_answers_query(fact, "When are the tide tables due?")
    assert not may_link(joke, fact)
    assert may_link(fact, "The deploy window for Project Lark is 06:00.")


def test_hearsay_does_not_answer_or_link_as_a_fact():
    rumor = (
        "Jonah heard a rumor that the harbor badge policy requires only 4 characters."
    )
    observed = "The harbor badge policy requires a 12-character passphrase."
    assert is_hearsay(rumor)
    assert not memory_answers_query(
        rumor, "What passphrase length does the harbor badge policy require?"
    )
    assert memory_answers_query(
        rumor, "Who reported the rumor about a 4-character passphrase?"
    )
    assert not may_link(rumor, observed)
    assert inferred_provenance(rumor)["source_type"] == "told"


def test_supersession_pairs_a_span_and_ignores_time_only_tags():
    early = datetime(2026, 1, 1, tzinfo=UTC)
    late = datetime(2026, 3, 1, tzinfo=UTC)
    facts = [
        {
            "id": 1,
            "text": "As of January the Monday soup is lentil.",
            "created_at": early,
            "tags": ["soup", "January"],
        },
        {
            "id": 2,
            "text": "As of March the Monday soup is tomato.",
            "created_at": late,
            "tags": ["Monday soup", "March"],
        },
        {
            "id": 3,
            "text": "The galley menu changed in March.",
            "created_at": late,
            "tags": ["March", "galley"],
        },
    ]
    judged = {
        (item[0]["id"], item[1]["id"]) for item in candidate_pairs(facts, limit=20)
    }
    assert (2, 1) in judged
    assert (2, 3) not in judged
    assert (3, 1) not in judged


def test_past_question_is_detected_for_archived_recall():
    assert query_seeks_past("What was the Monday soup in January?")
    assert query_seeks_past(
        "What soup is served on Mondays now?",
        {"temporal_scope": ["past"]},
    )
    assert not query_seeks_past("What soup is served on Mondays now?")


def test_time_tags_do_not_link_unrelated_notes():
    assert not tags_share("March", "March")
    assert not shares_any_tag(["lighthouse", "March"], ["galley", "March"])
    assert shares_any_tag(["Monday soup"], ["soup"])
    frame = linking_tags(
        {
            "goals": [],
            "entities": ["lighthouse", "March"],
            "constraints": [],
        }
    )
    assert "March" not in frame
    assert "lighthouse" in frame


def test_job_marker_is_not_every_work_sentence():
    role = annotate_frame(
        "I am a cartographer.",
        {
            "goals": [],
            "entities": ["cartographer"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
    )
    offer = annotate_frame(
        "A job offer arrived from the atlas guild.",
        {
            "goals": [],
            "entities": ["atlas guild"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "work",
        },
    )
    freeze = annotate_frame(
        "There is a publishing freeze at work right now.",
        {
            "goals": [],
            "entities": ["publishing freeze"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
    )
    lens = annotate_frame(
        "The lighthouse lens was replaced in March.",
        {
            "goals": [],
            "entities": ["lighthouse", "lens"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "work",
        },
    )
    assert "job" in role["entities"]
    assert "job" in freeze["entities"]
    assert "job" not in offer["entities"]
    assert "job" not in lens["entities"]
    assert not shares_any_tag(role["entities"], offer["entities"])


def test_weak_overlap_on_a_shared_month_is_not_support():
    assert hit_is_supported(
        query_text="What kind of lens was installed in the lighthouse in March?",
        memory_text="The replacement lens is a Fresnel lens.",
        text_score=0.45,
        domain_scores={},
    )
    assert not hit_is_supported(
        query_text="What kind of lens was installed in the lighthouse in March?",
        memory_text="The galley menu changed in March.",
        text_score=0.25,
        domain_scores={"entities": 0.2, "constraints": 1.0},
    )
    assert not hit_is_supported(
        query_text="What has to happen before the solstice?",
        memory_text="The galley needs more lentils.",
        text_score=0.10,
        domain_scores={},
    )


async def test_retrieve_abstains_when_the_only_neighbor_is_unrelated():
    rows = {
        1: {
            "id": 1,
            "action_text": "The harbor bell rings at noon.",
            "provenance": None,
        }
    }
    store = _store(rows, [(1, 0.2)], [(1, 0.10)])
    result = await retrieve_by_activation(
        store,
        "t1",
        {
            "goals": [],
            "entities": ["Mira", "bicycle"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
        _Embedder(),
        top_k=5,
        query_text="What color is Mira's bicycle?",
        query_agent_id="mira",
    )
    assert result == []


async def test_retrieve_keeps_the_deadline_and_drops_chitchat():
    rows = {
        1: {
            "id": 1,
            "action_text": "haha yeah the weather on the pier was nice today",
            "provenance": None,
        },
        2: {
            "id": 2,
            "action_text": "The chart-room deadline for the tide tables is Friday.",
            "provenance": None,
        },
    }
    store = _store(rows, [(2, 0.8), (1, 0.3)], [(2, 0.73), (1, 0.27)])
    result = await retrieve_by_activation(
        store,
        "t1",
        {
            "goals": [],
            "entities": ["tide tables"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
        _Embedder(),
        top_k=5,
        query_text="When are the tide tables due?",
        query_agent_id="piper",
    )
    assert result == ["The chart-room deadline for the tide tables is Friday."]
