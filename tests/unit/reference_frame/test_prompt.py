"""Unit tests for reference-frame prompt building."""

from pesto_core.reference_frame.config import ReferenceFrameGenConfig
from pesto_core.reference_frame.prompt import build_prompt


class TestBuildPrompt:
    """Test build_prompt output shape and constraints."""

    def test_prompt_contains_action(self) -> None:
        config = ReferenceFrameGenConfig()
        prompt = build_prompt("I want to find a job.", config)
        assert prompt.rstrip().endswith("Statement: I want to find a job.")

    def test_prompt_includes_max_lengths_from_config(self) -> None:
        config = ReferenceFrameGenConfig(
            max_goals=2,
            max_entities=4,
            max_emotional_valence=1,
            max_temporal_scope=2,
        )
        prompt = build_prompt("Test", config)
        assert "up to 2" in prompt
        assert "up to 4" in prompt

    def test_prompt_includes_allowed_domains(self) -> None:
        config = ReferenceFrameGenConfig(allowed_domains=("work", "personal", "social"))
        prompt = build_prompt("Test", config)
        assert "work" in prompt and "personal" in prompt and "social" in prompt

    def test_prompt_includes_allowed_temporal(self) -> None:
        config = ReferenceFrameGenConfig(allowed_temporal=("past", "present", "future"))
        prompt = build_prompt("Test", config)
        assert "past" in prompt and "present" in prompt and "future" in prompt

    def test_prompt_requests_six_keys_and_allows_empty(self) -> None:
        prompt = build_prompt("Test", ReferenceFrameGenConfig())
        for key in (
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
            "field",
        ):
            assert key in prompt
        assert "Empty arrays are correct" in prompt
        assert "[]" in prompt

    def test_constraints_name_a_blocker_when_asked(self) -> None:
        """A query about a blocker must still be told to name that limit,
        or the constraints channel never receives a vote."""
        prompt = build_prompt("Test", ReferenceFrameGenConfig())
        assert "blocking" in prompt
        assert "constraints" in prompt

    def test_few_shots_show_real_tags_and_empty_slots(self) -> None:
        prompt = build_prompt("Test", ReferenceFrameGenConfig())
        assert "my name is Sam Rivera" in prompt
        assert "i love tacos" in prompt
        assert "Nora hates oatmeal" in prompt
        assert "the hiring freeze has been lifted" in prompt
        assert "identity" in prompt
        assert "another named person" in prompt
        assert "mention the person" not in prompt
        assert "no specific constraints mentioned" not in prompt
