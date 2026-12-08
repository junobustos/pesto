"""Slug rules for topics. No database."""

import pytest

from pesto_core.long_term.topics import TopicError, validate_slug


def test_slug_accepts_wiki_style_addresses():
    assert validate_slug("rover") == "rover"
    assert validate_slug(" entities/rover ") == "entities/rover"
    assert validate_slug("concepts/stormwater_rover") == "concepts/stormwater_rover"
    assert validate_slug("raw.transcripts/week-1") == "raw.transcripts/week-1"


@pytest.mark.parametrize(
    "slug",
    [
        "",
        "Rover",
        "entities//rover",
        "../rover",
        "/rover",
        "rover/",
        "has space",
        "a" * 201,
    ],
)
def test_slug_rejects_unstable_addresses(slug):
    with pytest.raises(TopicError) as exc:
        validate_slug(slug)
    assert exc.value.status_code == 422
