"""Unit tests for reference-frame JSON response parsing."""

import json

import pytest

from pesto_core.reference_frame.parse import parse_json_response


class TestParseJsonResponse:
    """Test parse_json_response with various inputs."""

    def test_bare_json_object(self) -> None:
        text = (
            '{"goals": ["a"], "entities": [], "emotional_valence": [], '
            '"temporal_scope": [], "domain": "work"}'
        )
        out = parse_json_response(text)
        assert out == {
            "goals": ["a"],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "domain": "work",
        }

    def test_markdown_code_block_stripped(self) -> None:
        text = (
            '```json\n{"goals": ["run"], "entities": [], "emotional_valence": [], '
            '"temporal_scope": ["future"], "domain": "personal"}\n```'
        )
        out = parse_json_response(text)
        assert out["goals"] == ["run"]
        assert out["domain"] == "personal"

    def test_markdown_without_lang_stripped(self) -> None:
        text = (
            '```\n{"domain": "work", "goals": [], "entities": [], '
            '"emotional_valence": [], "temporal_scope": []}\n```'
        )
        out = parse_json_response(text)
        assert out["domain"] == "work"

    def test_invalid_json_raises(self) -> None:
        with pytest.raises(json.JSONDecodeError):
            parse_json_response("not valid json")

    def test_json_array_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="Expected JSON object"):
            parse_json_response("[1, 2, 3]")

    def test_json_string_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="Expected JSON object"):
            parse_json_response('"hello"')

    def test_whitespace_stripped(self) -> None:
        text = (
            '  \n  {"domain": "", "goals": [], "entities": [], '
            '"emotional_valence": [], "temporal_scope": []}  '
        )
        out = parse_json_response(text)
        assert out["domain"] == ""
