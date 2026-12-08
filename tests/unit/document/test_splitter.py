"""LLM-backed document splitter (ADR-009 / LIT-042) — unit tests.

The splitter turns one node into a ``SplitResult`` (reference frame, children,
canonical text, gist) via a single LLM call. A fake LLMClient returns canned
JSON so parsing, the atomic/split decision, the canonical rewrite, and failure
handling are exercised without a model.
"""

from __future__ import annotations

import json

import pytest
from loguru import logger

from pesto_core.document.decompose import SplitResult
from pesto_core.document.splitter import build_split_prompt, llm_split
from pesto_core.reference_frame.schemas import ReferenceFrame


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


class FakeLLM:
    def __init__(self, response: str) -> None:
        self.response = response
        self.prompts: list[str] = []

    async def generate(self, prompt: str, *, model: str | None = None, **kwargs) -> str:
        self.prompts.append(prompt)
        return self.response


@pytest.mark.parametrize("frame", ["goals: [storing]", {"entities": "badge"}, None])
async def test_malformed_frame_recovers_rf_from_original_without_split_rewrite(frame):
    content = (
        "Synthetic browser acceptance document.\n\n"
        "The saffron-blue access badge is stored in locker 23 at the greenhouse."
    )
    recovered = {
        "goals": ["store badge"],
        "entities": ["saffron-blue access badge", "locker 23", "greenhouse"],
        "emotional_valence": [],
        "temporal_scope": ["present"],
        "constraints": [],
        "field": "personal",
    }

    class RecoveryLLM:
        def __init__(self):
            self.calls = []

        async def generate(self, prompt, **kwargs):
            self.calls.append((prompt, kwargs))
            if len(self.calls) == 1:
                return json.dumps(
                    {
                        "atomic": False,
                        "reference_frame": frame,
                        "children": ["Untrusted child."],
                        "text": "Untrusted rewrite.",
                        "gist": "Untrusted gist.",
                    }
                )
            return json.dumps(recovered)

    client = RecoveryLLM()
    result = await llm_split(content, None, llm_client=client, model="local-model")

    assert result == SplitResult(ReferenceFrame(**recovered), [])
    assert (result.text or content) == content
    assert len(client.calls) == 2
    recovery_prompt, options = client.calls[1]
    assert content in recovery_prompt
    assert "Untrusted" not in recovery_prompt
    assert options["model"] == "local-model"
    assert options["temperature"] == 0.0
    assert options["response_schema"]["properties"]["entities"]["type"] == "ARRAY"


@pytest.mark.parametrize("failure", [RuntimeError("unavailable"), "not json", "[]"])
async def test_failed_rf_recovery_keeps_original_atomic_with_empty_frame(failure):
    class RecoveryLLM:
        def __init__(self):
            self.calls = 0

        async def generate(self, prompt, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(
                    {"atomic": True, "reference_frame": "invalid", "children": []}
                )
            if isinstance(failure, Exception):
                raise failure
            return failure

    client = RecoveryLLM()
    content = "The badge is in locker 23."
    result = await llm_split(content, None, llm_client=client)

    assert result == SplitResult(ReferenceFrame(), [])
    assert (result.text or content) == content
    assert client.calls == 2


@pytest.mark.parametrize(
    "malformed",
    [
        {"entities": [{"nested": "not an entity"}, 7]},
        {"entities": [7]},
        {"entities": "not a list"},
        {"field": {"nested": "personal"}},
        {"domain": 7},
    ],
)
async def test_malformed_rf_recovery_discards_entire_frame_before_coercion(malformed):
    class RecoveryLLM:
        def __init__(self):
            self.calls = 0

        async def generate(self, prompt, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(
                    {
                        "atomic": False,
                        "reference_frame": "invalid",
                        "children": ["Untrusted child."],
                        "text": "Untrusted rewrite.",
                        "gist": "Untrusted gist.",
                    }
                )
            return json.dumps({"goals": ["must also be discarded"], **malformed})

    client = RecoveryLLM()
    content = "The synthetic badge is in locker 23."
    result = await llm_split(content, None, llm_client=client)

    assert result == SplitResult(ReferenceFrame(), [])
    assert (result.text or content) == content
    assert client.calls == 2


@pytest.mark.parametrize("failure_call", [1, 2], ids=["split", "rf-recovery"])
async def test_provider_exceptions_do_not_log_original_content(
    failure_call, captured_pesto_logs
):
    content = "SYNTHETIC_PRIVATE_SENTINEL badge location."

    class FailingLLM:
        def __init__(self):
            self.calls = 0

        async def generate(self, prompt, **kwargs):
            self.calls += 1
            if self.calls == failure_call:
                raise RuntimeError(f"Provider rejected request: {prompt}")
            return json.dumps(
                {
                    "atomic": False,
                    "reference_frame": "invalid",
                    "children": ["Untrusted child."],
                    "text": "Untrusted rewrite.",
                    "gist": "Untrusted gist.",
                }
            )

    messages = captured_pesto_logs
    client = FailingLLM()
    result = await llm_split(content, None, llm_client=client)

    assert result == SplitResult(ReferenceFrame(), [])
    assert (result.text or content) == content
    assert client.calls == failure_call
    assert messages
    expected_warning = (
        "LLM document split failed; treating node as atomic"
        if failure_call == 1
        else "LLM reference-frame generation failed"
    )
    assert expected_warning in "".join(messages)
    assert "SYNTHETIC_PRIVATE_SENTINEL" not in "".join(messages)
    assert "Untrusted" not in "".join(messages)


async def test_parse_exception_does_not_log_original_content(
    monkeypatch, captured_pesto_logs
):
    sentinel = "SYNTHETIC_PRIVATE_PARSE_SENTINEL"

    def fail_parse(response):
        raise ValueError(f"Invalid response containing {sentinel}")

    monkeypatch.setattr("pesto_core.document.splitter.parse_json_response", fail_parse)
    messages = captured_pesto_logs
    result = await llm_split(sentinel, None, llm_client=FakeLLM("invalid"))

    assert result == SplitResult(ReferenceFrame(), [])
    assert messages
    assert "Failed to parse split response as JSON" in "".join(messages)
    assert sentinel not in "".join(messages)


@pytest.mark.parametrize("domain_key", ["field", "domain"])
async def test_valid_list_frame_and_legacy_domain_do_not_trigger_recovery(domain_key):
    frame = {
        "goals": ["store badge"],
        "entities": ["badge", "locker 23"],
        "emotional_valence": ["neutral"],
        "temporal_scope": ["present"],
        "constraints": ["greenhouse storage"],
        domain_key: "personal",
    }
    client = FakeLLM(
        json.dumps({"atomic": True, "reference_frame": frame, "children": []})
    )

    result = await llm_split("The badge is in locker 23.", None, llm_client=client)

    assert result.reference_frame == ReferenceFrame(
        **{key: value for key, value in frame.items() if key != domain_key},
        field="personal",
    )
    assert len(client.prompts) == 1


async def test_captured_string_reference_frame_preserves_original_content():
    # Synthetic qwen2.5:14b response captured during source acceptance.
    payload = {
        "atomic": True,
        "reference_frame": (
            "goals: [storing], entities: [violet lantern, silver locker], "
            "emotional_valence: [neutral], temporal_scope: [present], "
            "constraints: [storage location]"
        ),
        "children": [],
        "text": "The violet lantern is stored in the silver locker.",
        "gist": "The violet lantern is kept in the silver locker.",
    }
    content = "The violet lantern is stored in the silver locker."
    result = await llm_split(content, None, llm_client=FakeLLM(json.dumps(payload)))

    assert result == SplitResult(ReferenceFrame(), [])
    assert (result.text or content) == content


@pytest.mark.parametrize(
    "invalid",
    [{"reference_frame": value} for value in (None, [], 7, False)]
    + [
        {"reference_frame": {field: value}}
        for field in (
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
        )
        for value in (None, "not a list", {}, ["valid", {"nested": "object"}], [1])
    ]
    + [
        {"reference_frame": {field: value}}
        for field in ("field", "domain")
        for value in (None, [], {}, 1, False)
    ]
    + [{"atomic": value} for value in (None, "false", 0, 1, [], {})]
    + [
        {"children": value}
        for value in (None, "not a list", {}, 1, ["valid", {}], [None], [True])
    ],
)
async def test_invalid_split_shapes_discard_rewrite_and_children(invalid):
    payload = {
        "atomic": False,
        "reference_frame": {"goals": ["valid"]},
        "children": ["child"],
        "text": "Untrusted replacement.",
        "gist": "Untrusted summary.",
        **invalid,
    }
    result = await llm_split("Original.", None, llm_client=FakeLLM(json.dumps(payload)))
    assert result == SplitResult(ReferenceFrame(), [])


@pytest.mark.parametrize("payload", [[], None, True, 42, "a string", {}])
async def test_invalid_root_is_atomic(payload):
    result = await llm_split("Original.", None, llm_client=FakeLLM(json.dumps(payload)))
    assert result == SplitResult(ReferenceFrame(), [])


async def test_split_returns_children_when_non_atomic():
    payload = json.dumps(
        {
            "atomic": False,
            # field is constrained to the allowed domains (work/personal/social)
            "reference_frame": {"field": "work", "goals": ["explain X"]},
            "children": ["part one", "part two"],
        }
    )
    result = await llm_split("big text", None, None, llm_client=FakeLLM(payload))
    assert isinstance(result, SplitResult)
    assert result.children == ["part one", "part two"]
    assert result.reference_frame.field == "work"
    assert "explain X" in result.reference_frame.goals


async def test_atomic_response_yields_no_children_even_if_present():
    payload = json.dumps(
        {"atomic": True, "reference_frame": {}, "children": ["ignored"]}
    )
    result = await llm_split("a fact", None, None, llm_client=FakeLLM(payload))
    assert result.children == []


async def test_canonical_text_and_gist_are_parsed():
    payload = json.dumps(
        {
            "atomic": True,
            "reference_frame": {},
            "children": [],
            "text": "Alex Example led the migration to Library Tools.",
            "gist": "A migration accomplishment from the resume.",
        }
    )
    result = await llm_split("Library Tools", None, None, llm_client=FakeLLM(payload))
    assert result.text == "Alex Example led the migration to Library Tools."
    assert result.gist == "A migration accomplishment from the resume."


async def test_blank_or_missing_text_and_gist_become_none():
    payload = json.dumps(
        {"atomic": True, "reference_frame": {}, "children": [], "text": "   "}
    )
    result = await llm_split("a fact", None, None, llm_client=FakeLLM(payload))
    assert result.text is None
    assert result.gist is None


async def test_non_string_text_and_gist_are_ignored():
    payload = json.dumps(
        {
            "atomic": True,
            "reference_frame": {},
            "children": [],
            "text": 42,
            "gist": ["not a string"],
        }
    )
    result = await llm_split("a fact", None, None, llm_client=FakeLLM(payload))
    assert result.text is None
    assert result.gist is None


async def test_blank_children_are_dropped():
    payload = json.dumps(
        {"atomic": False, "reference_frame": {}, "children": ["real", "   ", ""]}
    )
    result = await llm_split("text", None, None, llm_client=FakeLLM(payload))
    assert result.children == ["real"]


async def test_unparseable_response_is_treated_as_atomic():
    result = await llm_split("text", None, None, llm_client=FakeLLM("not json!!"))
    assert result.children == []
    assert result.reference_frame == ReferenceFrame()
    assert result.text is None
    assert result.gist is None


async def test_parent_rf_and_gist_are_included_in_the_prompt():
    parent = ReferenceFrame(field="research", goals=["explain X"])
    prompt = build_split_prompt(
        "a section", parent, "The document describes Alex's catalog project."
    )
    assert "research" in prompt
    assert "explain X" in prompt
    assert "The document describes Alex's catalog project." in prompt
    assert "a section" in prompt


async def test_prompt_demands_canonical_rewrite_not_verbatim_extraction():
    prompt = build_split_prompt("some text", None, None)
    # LIT-042: the extractive instruction is gone; every node gets a canonical
    # self-contained rewrite and a one-sentence gist, under a faithfulness rule.
    assert "preserving the original wording" not in prompt
    assert '"text"' in prompt
    assert '"gist"' in prompt
    assert "third-person" in prompt
    assert "add no fact" in prompt
