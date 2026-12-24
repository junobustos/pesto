"""Whole-word tag overlap, and the work and identity clusters.

The sentences here are a held-out mirror of a fresh Space. They are not
the few-shots in the extractor prompt.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pesto_core.long_term.consolidation.supersede import candidate_pairs
from pesto_core.long_term.links import (
    linking_tags,
    pairs_from_shared_tags,
    tags_share,
)
from pesto_core.reference_frame.markers import annotate_frame

NAME = "My name is Lina Cho"
SAW = "Omar saw a pottery exhibit"
FREEZE = "There is a publishing freeze at work right now"
FILM = "My favorite film is Paper Boats by Ren Sato"
SPOUSE = "Omar is my husband"
RISOTTO = "I love mushroom risotto"
HATES = "Omar hates risotto"
ROLE = "I am a cartographer"
PIZZA = "I love pizza"
PRIYA = "Priya hates pizza"
GLAD = "I am glad the weather is warm"
WALK = "Yesterday I walked to the market"
VISIT = "Last year I visited Kyoto"
FAN = "I am a fan of silent films"
AGE = "I am 41 years old"
HOME = "I grew up in Oaxaca"


def _careless(field: str, entities: list[str], **extra) -> dict:
    """A small model that files the field wrong and echoes filler tags."""
    frame = {
        "goals": extra.get("goals", []),
        "entities": list(entities),
        "emotional_valence": extra.get("emotional_valence", ["positive"]),
        "temporal_scope": extra.get("temporal_scope", ["present"]),
        "constraints": extra.get("constraints", []),
        "field": field,
    }
    return frame


HELD_OUT = {
    NAME: _careless("work", ["Lina Cho", "self", "identity"]),
    SAW: _careless("personal", ["Omar", "pottery exhibit"]),
    FREEZE: _careless(
        "personal",
        ["publishing freeze", "work"],
        constraints=["publishing freeze"],
        emotional_valence=[],
    ),
    FILM: _careless("social", ["Paper Boats", "Ren Sato"]),
    SPOUSE: _careless("personal", ["Omar", "husband", "you"]),
    RISOTTO: _careless("work", ["mushroom risotto", "identity", "job"]),
    HATES: _careless("personal", ["Omar", "risotto"]),
    ROLE: _careless("personal", ["cartographer"]),
    PIZZA: _careless("work", ["pizza", "identity"]),
    PRIYA: _careless("personal", ["Priya", "pizza"]),
    GLAD: _careless("personal", ["weather", "identity"], emotional_valence=["glad"]),
    WALK: _careless("personal", [], temporal_scope=["past"], emotional_valence=[]),
    VISIT: _careless(
        "personal", ["Kyoto"], temporal_scope=["past"], emotional_valence=[]
    ),
    FAN: _careless("work", ["silent films", "identity", "job"]),
    AGE: _careless("social", []),
    HOME: _careless("work", ["Oaxaca"]),
}


def _rows():
    frames = {text: annotate_frame(text, raw) for text, raw in HELD_OUT.items()}
    order = list(HELD_OUT)
    rows = [
        (index, linking_tags(frames[text])) for index, text in enumerate(order, start=1)
    ]
    return frames, {text: index for index, text in enumerate(order, start=1)}, rows


def test_partial_span_plural_and_stopwords():
    assert tags_share("risotto", "mushroom risotto")
    assert tags_share("Mushroom Risotto", "risotto")
    assert tags_share("taco", "tacos")
    assert tags_share("tacos", "tacos al pastor")
    assert tags_share("Tacos", "tacos al pastor")
    assert tags_share("cities", "city hall")
    assert tags_share("Theo", "theo")
    assert tags_share("AI", "AI")
    assert tags_share("shipping freeze", "the shipping freeze")
    assert not tags_share("a", "a song")
    assert not tags_share("the", "the shipping freeze")
    assert not tags_share("my", "my name")
    assert not tags_share("the", "the")
    assert not tags_share("cat", "category")
    assert not tags_share("job", "job offer")
    assert not tags_share("jobs", "job")
    assert not tags_share("identity", "identity theft")
    assert not tags_share("identities", "identity")
    assert tags_share("job", "job")
    assert tags_share("identity", "Identity")
    assert not tags_share("positive", "positive")
    assert not tags_share("present", "present")
    assert not tags_share("work", "work")
    assert not tags_share("status", "statu")
    assert tags_share("business", "business")
    assert not tags_share("business", "busines")
    assert not tags_share("March", "March")
    assert not tags_share("January", "march")
    assert tags_share("Monday soup", "soup")


def test_held_out_clusters_link_food_work_and_identity_only():
    frames, index, rows = _rows()
    pairs = set(pairs_from_shared_tags(rows))

    def linked(left: str, right: str) -> bool:
        pair = tuple(sorted((index[left], index[right])))
        return pair in pairs

    assert frames[HATES]["field"] == "social"
    assert frames[PRIYA]["field"] == "social"
    assert frames[SAW]["field"] == "social"
    assert frames[SPOUSE]["field"] == "social"
    assert frames[FILM]["field"] == "personal"
    assert frames[RISOTTO]["field"] == "personal"
    assert frames[PIZZA]["field"] == "personal"
    assert frames[NAME]["field"] == "personal"
    assert frames[ROLE]["field"] == "work"
    assert frames[FREEZE]["field"] == "work"
    assert frames[FAN]["field"] == "personal"
    assert frames[GLAD]["field"] == "personal"
    assert frames[AGE]["field"] == "personal"
    assert frames[HOME]["field"] == "personal"

    assert "identity" in frames[NAME]["entities"]
    assert "identity" in frames[ROLE]["entities"]
    assert "identity" in frames[AGE]["entities"]
    assert "identity" in frames[HOME]["entities"]
    assert "job" in frames[ROLE]["entities"]
    assert "job" in frames[FREEZE]["entities"]
    offer = annotate_frame(
        "A job offer arrived from the atlas guild.",
        _careless("work", ["atlas guild", "job offer"]),
    )
    assert "job" not in offer["entities"]
    assert "identity" not in frames[RISOTTO]["entities"]
    assert "identity" not in frames[PIZZA]["entities"]
    assert "identity" not in frames[FILM]["entities"]
    assert "identity" not in frames[HATES]["entities"]
    assert "identity" not in frames[GLAD]["entities"]
    assert "identity" not in frames[FAN]["entities"]
    assert "job" not in frames[PIZZA]["entities"]
    assert "job" not in frames[RISOTTO]["entities"]
    assert "job" not in frames[FAN]["entities"]
    assert "self" not in frames[NAME]["entities"]
    assert "you" not in frames[SPOUSE]["entities"]
    assert "work" not in linking_tags(frames[FREEZE])

    assert linked(RISOTTO, HATES)
    assert linked(FREEZE, ROLE)
    assert linked(NAME, ROLE)
    assert linked(NAME, AGE)
    assert linked(NAME, HOME)
    assert linked(ROLE, AGE)
    assert linked(SAW, SPOUSE)
    assert linked(SAW, HATES)
    assert linked(SPOUSE, HATES)
    assert linked(PIZZA, PRIYA)

    assert not linked(NAME, RISOTTO)
    assert not linked(NAME, PIZZA)
    assert not linked(NAME, FILM)
    assert not linked(NAME, FREEZE)
    assert not linked(NAME, HATES)
    assert not linked(ROLE, PIZZA)
    assert not linked(ROLE, RISOTTO)
    assert not linked(ROLE, FAN)
    assert not linked(FREEZE, PIZZA)
    assert not linked(FREEZE, RISOTTO)
    assert not linked(RISOTTO, PIZZA)
    assert not linked(HATES, PIZZA)
    assert not linked(HATES, PRIYA)
    assert not linked(GLAD, NAME)
    assert not linked(GLAD, PIZZA)
    assert not linked(WALK, VISIT)
    assert not linked(FILM, SAW)
    assert not linked(FAN, FREEZE)


def test_markers_do_not_supersede_and_a_food_span_does_not_either():
    early = datetime(2026, 3, 1, tzinfo=UTC)
    late = datetime(2026, 3, 2, tzinfo=UTC)
    facts = [
        {
            "id": 1,
            "text": FREEZE,
            "created_at": early,
            "tags": ["publishing freeze", "job", "positive", "present"],
        },
        {
            "id": 2,
            "text": ROLE,
            "created_at": late,
            "tags": ["cartographer", "identity", "job"],
        },
        {
            "id": 3,
            "text": NAME,
            "created_at": early,
            "tags": ["Lina Cho", "identity"],
        },
        {
            "id": 4,
            "text": RISOTTO,
            "created_at": early,
            "tags": ["mushroom risotto", "positive"],
        },
        {
            "id": 5,
            "text": HATES,
            "created_at": late,
            "tags": ["Omar", "risotto"],
        },
    ]
    judged = {
        (item[0]["id"], item[1]["id"]) for item in candidate_pairs(facts, limit=20)
    }
    # A food span can be a candidate; the model still has to say it is an
    # update. Markers alone must not pair a freeze with a role or a name.
    assert (1, 2) not in judged
    assert (2, 3) not in judged
    assert (1, 3) not in judged
