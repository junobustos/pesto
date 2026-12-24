"""Unit tests for reference-frame generation logic (pipeline and LLM integration)."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from loguru import logger

from pesto_core.reference_frame import ReferenceFrame, generate_reference_frame
from pesto_core.reference_frame.config import ReferenceFrameGenConfig
from pesto_core.reference_frame.logic import (
    consensus_raw_frames,
    raw_dict_to_reference_frame,
)


@pytest.fixture
def captured_pesto_logs(monkeypatch):
    # CLI startup disables pesto_core globally. Isolate both activation rules
    # and their cache so enabling capture restores the exact incoming state.
    with monkeypatch.context() as logging_state:
        logging_state.setattr(
            logger._core, "activation_list", logger._core.activation_list.copy()
        )
        logging_state.setattr(logger._core, "enabled", logger._core.enabled.copy())
        logger.enable("pesto_core")
        messages = []
        handler = logger.add(lambda message: messages.append(str(message)))
        try:
            yield messages
        finally:
            logger.remove(handler)


def _raw(goals=(), entities=(), valence=(), temporal=(), field="work") -> dict:
    return {
        "goals": list(goals),
        "entities": list(entities),
        "emotional_valence": list(valence),
        "temporal_scope": list(temporal),
        "field": field,
    }


def _client_returning(*payloads: object) -> MagicMock:
    """Mock LLM client whose generate() returns each payload in order.

    A payload that is an Exception is raised instead of returned.
    """
    client = MagicMock()
    client.generate = AsyncMock(
        side_effect=[p if isinstance(p, Exception) else json.dumps(p) for p in payloads]
    )
    return client


@pytest.mark.parametrize("failure_stage", ["factory", "provider", "parser"])
async def test_extractor_failure_logs_do_not_include_private_exception_text(
    failure_stage, captured_pesto_logs
):
    sentinel = "SYNTHETIC_PRIVATE_RF_SENTINEL"
    client = _client_returning(_raw(goals=["must not survive"]))
    if failure_stage == "factory":
        target = "pesto_core.llm.create_llm_client"
        provided_client = None
    elif failure_stage == "provider":
        target = "unused"
        provided_client = _client_returning(RuntimeError(sentinel))
    else:
        target = "pesto_core.reference_frame.logic.parse_json_response"
        provided_client = client

    messages = captured_pesto_logs
    if failure_stage == "provider":
        result = await generate_reference_frame(sentinel, llm_client=provided_client)
    else:
        with patch(target, side_effect=ValueError(sentinel)):
            result = await generate_reference_frame(
                sentinel, llm_client=provided_client
            )

    assert result == ReferenceFrame()
    assert messages
    expected_warning = {
        "factory": "LLM reference-frame client creation failed",
        "provider": "LLM reference-frame generation failed",
        "parser": "Failed to parse LLM response as JSON",
    }[failure_stage]
    assert expected_warning in "".join(messages)
    assert sentinel not in "".join(messages)


class TestRawDictToReferenceFrame:
    """Test pure pipeline: raw dict -> constrained ReferenceFrame."""

    def test_applies_constraints_and_builds_reference_frame(self) -> None:
        raw = {
            "goals": ["find a job", "learn skills", "network", "extra"],
            "entities": ["resume", "computer"],
            "emotional_valence": ["hopeful"],
            "temporal_scope": ["future", "present"],
            "field": "work",
        }
        config = ReferenceFrameGenConfig(max_goals=2, max_entities=5)
        result = raw_dict_to_reference_frame(raw, config)
        assert isinstance(result, ReferenceFrame)
        assert result.goals == ["find a job", "learn skills"]
        assert result.entities == ["resume", "computer"]
        assert result.field == "work"

    def test_uses_default_config_when_not_passed(self) -> None:
        raw = {
            "goals": [],
            "entities": [],
            "emotional_valence": [],
            "temporal_scope": [],
            "field": "personal",
        }
        result = raw_dict_to_reference_frame(raw)
        assert result.field == "personal"


class TestGenerateReferenceFrameWithMockLLM:
    """Test generate_reference_frame with a mock LLM client."""

    async def test_valid_json_returns_reference_frame_with_constraints_applied(
        self,
    ) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(
            return_value=json.dumps(
                {
                    "goals": ["find a job", "learn skills", "network", "extra"],
                    "entities": ["resume", "computer"],
                    "emotional_valence": ["hopeful"],
                    "temporal_scope": ["future", "present"],
                    "field": "work",
                }
            )
        )
        config = ReferenceFrameGenConfig(max_goals=2, max_entities=5)
        result = await generate_reference_frame(
            "I want to find a new job.",
            llm_client=mock_client,
            config=config,
        )
        assert isinstance(result, ReferenceFrame)
        assert result.goals == ["find a job", "learn skills"]
        assert result.entities == ["resume", "computer"]
        assert "job" not in result.entities
        assert result.field == "work"
        mock_client.generate.assert_called_once()

    async def test_client_raises_returns_empty_reference_frame(self) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(side_effect=RuntimeError("API error"))
        result = await generate_reference_frame(
            "I am happy.",
            llm_client=mock_client,
        )
        assert isinstance(result, ReferenceFrame)
        assert result.goals == []
        assert result.entities == []
        assert result.field == ""

    async def test_invalid_json_returns_empty_reference_frame(self) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value="not valid json at all")
        result = await generate_reference_frame(
            "Hello.",
            llm_client=mock_client,
        )
        assert isinstance(result, ReferenceFrame)
        assert result.goals == []
        assert result.field == ""

    async def test_non_dict_json_returns_empty_reference_frame(self) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value="[1, 2, 3]")
        result = await generate_reference_frame(
            "Hello.",
            llm_client=mock_client,
        )
        assert isinstance(result, ReferenceFrame)
        assert result.goals == []
        assert result.field == ""

    async def test_json_with_markdown_code_block_parsed(self) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(
            return_value=(
                "```json\n"
                '{"goals": ["run"], "entities": [], "emotional_valence": [], '
                '"temporal_scope": ["future"], "field": "personal"}\n```'
            )
        )
        result = await generate_reference_frame(
            "I want to run a marathon.",
            llm_client=mock_client,
        )
        assert isinstance(result, ReferenceFrame)
        assert result.goals == ["run"]
        assert result.field == "personal"

    async def test_model_passed_through_to_client(self) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(
            return_value=json.dumps(
                {
                    "goals": [],
                    "entities": [],
                    "emotional_valence": [],
                    "temporal_scope": [],
                    "field": "work",
                }
            )
        )
        await generate_reference_frame(
            "Test.",
            llm_client=mock_client,
            model="gemini-2.5-flash",
        )
        mock_client.generate.assert_called_once()
        call_kwargs = mock_client.generate.call_args[1]
        assert call_kwargs.get("model") == "gemini-2.5-flash"


class TestDeterminismControls:
    """Every LLM call must be pinned: temperature from config, schema-constrained."""

    async def test_temperature_zero_and_schema_passed_to_client(self) -> None:
        mock_client = _client_returning(_raw(goals=["ship"]))
        await generate_reference_frame("Ship the release.", llm_client=mock_client)
        kwargs = mock_client.generate.call_args.kwargs
        assert kwargs["temperature"] == 0.0
        schema = kwargs["response_schema"]
        assert schema["properties"]["field"]["enum"] == ["work", "personal", "social"]
        assert set(schema["required"]) == {
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
            "field",
        }

    async def test_config_temperature_respected(self) -> None:
        mock_client = _client_returning(_raw())
        config = ReferenceFrameGenConfig(temperature=0.5)
        await generate_reference_frame(
            "Anything.", llm_client=mock_client, config=config
        )
        assert mock_client.generate.call_args.kwargs["temperature"] == 0.5


class TestConsensusRawFrames:
    """Pure majority-vote merge of N raw RF samples."""

    def test_empty_input_returns_empty_dict(self) -> None:
        assert consensus_raw_frames([]) == {}

    def test_single_sample_passes_through(self) -> None:
        raw = _raw(goals=["ship"], field="work")
        assert consensus_raw_frames([raw]) == raw

    def test_majority_keeps_quorum_values_only(self) -> None:
        raws = [
            _raw(goals=["deploy", "test"], field="work"),
            _raw(goals=["deploy", "test"], field="work"),
            _raw(goals=["deploy", "stray"], field="work"),
        ]
        merged = consensus_raw_frames(raws)
        assert merged["goals"] == ["deploy", "test"]

    def test_order_is_deterministic_regardless_of_sample_order(self) -> None:
        raws = [
            _raw(entities=["beta", "alpha"], field="work"),
            _raw(entities=["alpha", "beta"], field="work"),
            _raw(entities=["beta", "alpha"], field="work"),
        ]
        merged_fwd = consensus_raw_frames(raws)
        merged_rev = consensus_raw_frames(list(reversed(raws)))
        assert merged_fwd["entities"] == merged_rev["entities"]
        # same count for both values -> alphabetical tiebreak
        assert merged_fwd["entities"] == ["alpha", "beta"]

    def test_field_takes_majority(self) -> None:
        raws = [_raw(field="work"), _raw(field="personal"), _raw(field="work")]
        assert consensus_raw_frames(raws)["field"] == "work"

    def test_field_tie_breaks_alphabetically(self) -> None:
        raws = [_raw(field="work"), _raw(field="personal")]
        assert consensus_raw_frames(raws)["field"] == "personal"

    def test_case_variants_of_same_value_count_as_one(self) -> None:
        """'AWS'/'aws'/'Aws' is one value wobbling in case, not three values —
        splitting the vote would drop a value every sample agreed on."""
        raws = [
            _raw(entities=["AWS"], field="work"),
            _raw(entities=["aws"], field="work"),
            _raw(entities=["Aws"], field="work"),
        ]
        merged = consensus_raw_frames(raws)
        assert len(merged["entities"]) == 1
        assert merged["entities"][0].lower() == "aws"

    def test_majority_spelling_is_kept_as_representative(self) -> None:
        raws = [
            _raw(entities=["AWS"], field="work"),
            _raw(entities=["AWS"], field="work"),
            _raw(entities=["aws"], field="work"),
        ]
        assert consensus_raw_frames(raws)["entities"] == ["AWS"]

    def test_case_variants_within_one_sample_vote_once(self) -> None:
        """Within-sample dedupe must also be case-insensitive — one sample
        listing both spellings cannot reach quorum on its own."""
        raws = [
            _raw(entities=["AWS", "aws"], field="work"),
            _raw(entities=[], field="work"),
            _raw(entities=[], field="work"),
        ]
        assert consensus_raw_frames(raws)["entities"] == []

    def test_constraints_participate_in_consensus(self) -> None:
        raws = [
            {**_raw(field="work"), "constraints": ["legacy dependency", "review lag"]},
            {**_raw(field="work"), "constraints": ["legacy dependency"]},
            {**_raw(field="work"), "constraints": ["legacy dependency", "stray"]},
        ]
        assert consensus_raw_frames(raws)["constraints"] == ["legacy dependency"]


class TestConsensusSampling:
    """consensus_samples > 1 samples the LLM N times and majority-votes."""

    async def test_samples_n_times_and_keeps_majority(self) -> None:
        mock_client = _client_returning(
            _raw(goals=["deploy", "test"], field="work"),
            _raw(goals=["deploy"], field="work"),
            _raw(goals=["deploy", "stray"], field="personal"),
        )
        config = ReferenceFrameGenConfig(consensus_samples=3)
        result = await generate_reference_frame(
            "Deploy and test.", llm_client=mock_client, config=config
        )
        assert mock_client.generate.call_count == 3
        assert result.goals == ["deploy"]
        assert result.field == "work"

    async def test_partial_failures_use_successful_samples(self) -> None:
        mock_client = _client_returning(
            RuntimeError("API error"),
            _raw(goals=["ship"], field="work"),
            _raw(goals=["ship"], field="work"),
        )
        config = ReferenceFrameGenConfig(consensus_samples=3)
        result = await generate_reference_frame(
            "Ship it.", llm_client=mock_client, config=config
        )
        assert result.goals == ["ship"]
        assert result.field == "work"

    async def test_all_failures_return_empty_frame(self) -> None:
        mock_client = _client_returning(
            RuntimeError("boom"), RuntimeError("boom"), RuntimeError("boom")
        )
        config = ReferenceFrameGenConfig(consensus_samples=3)
        result = await generate_reference_frame(
            "Doomed.", llm_client=mock_client, config=config
        )
        assert result == ReferenceFrame()

    def test_consensus_samples_must_be_positive(self) -> None:
        with pytest.raises(ValueError):
            ReferenceFrameGenConfig(consensus_samples=0)


class TestGenerateReferenceFrameDefaultClient:
    """The llm_client=None fallback builds its client via create_llm_client."""

    async def test_fallback_uses_factory_client(self) -> None:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(
            return_value=json.dumps(
                {
                    "goals": ["find a job"],
                    "entities": ["resume"],
                    "emotional_valence": ["hopeful"],
                    "temporal_scope": ["future"],
                    "field": "work",
                }
            )
        )
        with patch(
            "pesto_core.llm.create_llm_client", return_value=mock_client
        ) as factory:
            result = await generate_reference_frame("I want to find a new job.")
        factory.assert_called_once()
        assert mock_client.generate.called
        assert result.goals == ["find a job"]

    async def test_factory_failure_returns_empty_reference_frame(self) -> None:
        with patch(
            "pesto_core.llm.create_llm_client",
            side_effect=ValueError("no provider configured"),
        ):
            result = await generate_reference_frame("I want to find a new job.")
        assert result == ReferenceFrame()
