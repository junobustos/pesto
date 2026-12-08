"""Unit tests for reference-frame config and constraint application."""

import pytest

from pesto_core.reference_frame.config import (
    DEFAULT_REFERENCE_FRAME_GEN_CONFIG,
    ReferenceFrameGenConfig,
    apply_constraints,
)


class TestReferenceFrameGenConfig:
    """Test config validation."""

    def test_default_domain_must_be_allowed_if_non_empty(self) -> None:
        with pytest.raises(
            ValueError, match="default_domain must be in allowed_domains"
        ):
            ReferenceFrameGenConfig(
                allowed_domains=("work", "personal"),
                default_domain="invalid",
            )

    def test_default_domain_empty_allowed(self) -> None:
        config = ReferenceFrameGenConfig(default_domain="")
        assert config.default_domain == ""


class TestApplyConstraints:
    """Test constraint post-processing."""

    def test_truncates_lists_to_max_length(self) -> None:
        config = ReferenceFrameGenConfig(
            max_goals=2,
            max_entities=3,
            max_emotional_valence=1,
            max_temporal_scope=2,
        )
        raw = {
            "goals": ["a", "b", "c", "d"],
            "entities": ["x", "y", "z", "w"],
            "emotional_valence": ["sad", "happy"],
            "temporal_scope": ["past", "present", "future"],
            "domain": "work",
        }
        out = apply_constraints(raw, config)
        assert out["goals"] == ["a", "b"]
        assert out["entities"] == ["x", "y", "z"]
        assert out["emotional_valence"] == ["sad"]
        assert out["temporal_scope"] == ["past", "present"]

    def test_domain_normalized_to_allowed(self) -> None:
        config = ReferenceFrameGenConfig(allowed_domains=("work", "personal", "social"))
        raw = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "domain": "WORK",
        }
        out = apply_constraints(raw, config)
        assert out["field"] == "work"

    def test_domain_invalid_falls_back_to_default(self) -> None:
        config = ReferenceFrameGenConfig(
            allowed_domains=("work", "personal", "social"),
            default_domain="personal",
        )
        raw = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "domain": "invalid",
        }
        out = apply_constraints(raw, config)
        assert out["field"] == "personal"

    def test_temporal_scope_filtered_to_allowed_only(self) -> None:
        config = ReferenceFrameGenConfig(
            allowed_temporal=("past", "present", "future"),
            max_temporal_scope=5,
        )
        raw = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": ["past", "maybe", "present", "future", "never"],
            "domain": "",
        }
        out = apply_constraints(raw, config)
        assert out["temporal_scope"] == ["past", "present", "future"]

    def test_none_or_non_list_fields_become_empty_lists(self) -> None:
        raw = {
            "goals": None,
            "entities": "not a list",
            "emotional_valence": [],
            "temporal_scope": None,
            "domain": "",
        }
        out = apply_constraints(raw, DEFAULT_REFERENCE_FRAME_GEN_CONFIG)
        assert out["goals"] == []
        assert out["entities"] == []
        assert out["emotional_valence"] == []
        assert out["temporal_scope"] == []
        assert out["field"] == ""


class TestConstraintsDomainClamping:
    def test_constraints_truncated_to_max(self) -> None:
        raw = {"constraints": ["a", "b", "c", "d"]}
        config = ReferenceFrameGenConfig(max_constraints=3)
        assert apply_constraints(raw, config)["constraints"] == ["a", "b", "c"]

    def test_missing_constraints_becomes_empty_list(self) -> None:
        assert apply_constraints({})["constraints"] == []

    def test_default_max_constraints_is_three(self) -> None:
        assert DEFAULT_REFERENCE_FRAME_GEN_CONFIG.max_constraints == 3
