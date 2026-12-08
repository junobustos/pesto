"""Unit tests for the Gemini structured-output schema builder."""

from pesto_core.reference_frame.config import (
    DEFAULT_REFERENCE_FRAME_GEN_CONFIG,
    ReferenceFrameGenConfig,
)
from pesto_core.reference_frame.response_schema import build_response_schema


class TestBuildResponseSchema:
    def test_reflects_config_limits(self) -> None:
        config = ReferenceFrameGenConfig(
            max_goals=2,
            max_entities=4,
            max_emotional_valence=1,
            max_temporal_scope=2,
        )
        schema = build_response_schema(config)
        props = schema["properties"]
        assert props["goals"]["maxItems"] == 2
        assert props["entities"]["maxItems"] == 4
        assert props["emotional_valence"]["maxItems"] == 1
        assert props["temporal_scope"]["maxItems"] == 2

    def test_enums_come_from_config(self) -> None:
        config = ReferenceFrameGenConfig(
            allowed_domains=("work", "personal"),
            allowed_temporal=("past", "future"),
        )
        schema = build_response_schema(config)
        props = schema["properties"]
        assert props["temporal_scope"]["items"]["enum"] == ["past", "future"]
        assert props["field"]["enum"] == ["work", "personal"]

    def test_requires_all_six_keys(self) -> None:
        schema = build_response_schema(DEFAULT_REFERENCE_FRAME_GEN_CONFIG)
        assert set(schema["required"]) == {
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
            "field",
        }

    def test_constraints_property_reflects_config(self) -> None:
        config = ReferenceFrameGenConfig(max_constraints=2)
        props = build_response_schema(config)["properties"]
        assert props["constraints"]["maxItems"] == 2
        assert props["constraints"]["items"] == {"type": "STRING"}

    def test_accepted_by_gemini_generation_config(self) -> None:
        from google.genai import types

        schema = build_response_schema(DEFAULT_REFERENCE_FRAME_GEN_CONFIG)
        config = types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=schema,
        )
        assert config.response_schema == schema
