"""Topic gist model output is accepted only as validated gist text."""

import json

import pytest

from pesto_core.long_term.consolidation.prompts import parse_topic_gist
from pesto_core.long_term.topics import TopicError, dream_may_overwrite_gist


def test_parse_topic_gist_accepts_a_json_object():
    text = parse_topic_gist('{"gist": " The rover inspects the pond. "}')
    assert text == "The rover inspects the pond."


def test_parse_topic_gist_strips_a_code_fence():
    raw = '```json\n{"gist": "Pond inspection."}\n```'
    assert parse_topic_gist(raw) == "Pond inspection."


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "not json", "{", "[]", "{}", '{"gist": ""}', '{"gist": 1}', "null"],
)
def test_parse_topic_gist_rejects_invalid_output(raw):
    with pytest.raises((ValueError, json.JSONDecodeError, TopicError)):
        parse_topic_gist(raw)


def test_dream_overwrite_policy():
    assert dream_may_overwrite_gist(
        gist_revision=0,
        current_gist_id=None,
        pinned=True,
        gist_origin=None,
        allow_dream_overwrite=False,
    )
    assert dream_may_overwrite_gist(
        gist_revision=2,
        current_gist_id=9,
        pinned=False,
        gist_origin="dream",
        allow_dream_overwrite=False,
    )
    assert not dream_may_overwrite_gist(
        gist_revision=2,
        current_gist_id=9,
        pinned=False,
        gist_origin="manual",
        allow_dream_overwrite=False,
    )
    assert not dream_may_overwrite_gist(
        gist_revision=2,
        current_gist_id=9,
        pinned=True,
        gist_origin="dream",
        allow_dream_overwrite=False,
    )
    assert dream_may_overwrite_gist(
        gist_revision=2,
        current_gist_id=9,
        pinned=True,
        gist_origin="manual",
        allow_dream_overwrite=True,
    )
