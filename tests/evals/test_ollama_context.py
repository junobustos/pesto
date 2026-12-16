"""Ollama context lock for the memory eval. No model and no database."""

import argparse
import os
from pathlib import Path

import pytest

from evals.ollama_context import (
    CONTEXT_LENGTH,
    Mem0ContextError,
    ThreadObservation,
    abort_if_invalid,
    context_from_ps,
    install_ollama_context,
    is_context_error,
    overflow_reason,
    pin_server_context,
    run_settings,
    text_was_truncated,
)
from evals.report import render_markdown
from evals.run import _run_system, ensure_ollama
from evals.systems.mem0_sys import Mem0System

ROOT = Path(__file__).resolve().parents[2]


def test_context_length_is_16384():
    assert CONTEXT_LENGTH == 16384


def test_pin_server_context_sets_env(monkeypatch):
    monkeypatch.delenv("OLLAMA_CONTEXT_LENGTH", raising=False)
    pin_server_context()
    assert os.environ["OLLAMA_CONTEXT_LENGTH"] == "16384"


def test_ensure_ollama_starts_server_with_context_length(monkeypatch):
    monkeypatch.delenv("OLLAMA_CONTEXT_LENGTH", raising=False)
    monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    seen = {}
    calls = {"n": 0}

    def up():
        calls["n"] += 1
        return calls["n"] > 1

    def popen(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["env"] = os.environ.get("OLLAMA_CONTEXT_LENGTH")
        return object()

    monkeypatch.setattr("evals.run._ollama_up", up)
    monkeypatch.setattr("evals.run.shutil.which", lambda _name: "/usr/bin/ollama")
    monkeypatch.setattr("evals.run.subprocess.Popen", popen)
    monkeypatch.setattr("evals.run._pull_if_missing", lambda _model: None)
    monkeypatch.setattr("evals.run.time.sleep", lambda _seconds: None)
    assert ensure_ollama("qwen2.5:7b") is None
    assert seen["cmd"][:2] == ["/usr/bin/ollama", "serve"]
    assert seen["env"] == "16384"


def test_workflow_sets_context_before_the_server_starts():
    text = (ROOT / ".github/workflows/memory-eval.yml").read_text(encoding="utf-8")
    assert 'OLLAMA_CONTEXT_LENGTH: "16384"' in text
    assert text.index("OLLAMA_CONTEXT_LENGTH") < text.index("ollama serve")


def test_context_error_detects_ollama_window_failures():
    exc = RuntimeError(
        "the request exceeds the available context size (4096 tokens), "
        "try increasing it"
    )
    assert is_context_error(exc)
    assert not is_context_error(RuntimeError("connection reset by peer"))


def test_overflow_when_add_fails_because_the_prompt_is_too_long():
    reason = overflow_reason(
        error=RuntimeError("prompt too long for context length"),
        stored=0,
        prompt_eval_count=None,
        observed_context=4096,
        message_chars=0,
    )
    assert reason
    assert "16384" in reason


def test_overflow_when_add_stores_nothing_because_the_window_is_4096():
    reason = overflow_reason(
        error=None,
        stored=0,
        prompt_eval_count=4096,
        observed_context=4096,
        message_chars=32000,
    )
    assert reason
    assert "not scored" in reason.casefold() or "invalid" in reason.casefold()


def test_overflow_when_loaded_context_is_below_the_lock_even_if_a_fragment_stored():
    reason = overflow_reason(
        error=None,
        stored=1,
        prompt_eval_count=4096,
        observed_context=4096,
        message_chars=32000,
    )
    assert reason


def test_full_prompt_that_fits_is_valid_even_if_the_char_estimate_is_high():
    assert (
        overflow_reason(
            error=None,
            stored=0,
            prompt_eval_count=8017,
            observed_context=16384,
            message_chars=40000,
        )
        is None
    )


def test_unevaluated_tail_without_a_loaded_context_is_invalid():
    reason = overflow_reason(
        error=None,
        stored=0,
        prompt_eval_count=4096,
        observed_context=None,
        message_chars=32000,
    )
    assert reason
    assert "truncated" in reason.casefold()


def test_empty_add_is_valid_when_the_prompt_fits_in_16384():
    assert (
        overflow_reason(
            error=None,
            stored=0,
            prompt_eval_count=8000,
            observed_context=16384,
            message_chars=32000,
        )
        is None
    )


def test_unrelated_empty_add_is_valid_without_a_context_signal():
    assert (
        overflow_reason(
            error=RuntimeError("connection reset by peer"),
            stored=0,
            prompt_eval_count=80,
            observed_context=16384,
            message_chars=400,
        )
        is None
    )


def test_text_longer_than_the_evaluated_tokens_is_truncation():
    assert text_was_truncated(32000, 4096)
    assert not text_was_truncated(32000, 8200)
    assert not text_was_truncated(400, 80)


def test_ps_payload_reports_the_loaded_context():
    payload = {
        "models": [
            {"name": "qwen2.5:3b", "context_length": 16384},
            {"name": "other:7b", "context_length": 4096},
        ]
    }
    assert context_from_ps(payload, "qwen2.5:3b") == 16384
    assert context_from_ps(payload, "missing") is None


def test_mem0_chat_sends_num_ctx_for_every_model():
    seen = {}

    class Client:
        def chat(self, **kwargs):
            seen["options"] = kwargs["options"]
            seen["model"] = kwargs["model"]
            return {"message": {"content": "{}"}, "prompt_eval_count": 1200}

    observation = ThreadObservation()
    client = Client()
    install_ollama_context(client, observation)
    client.chat(
        model="qwen2.5:7b",
        messages=[{"role": "user", "content": "The buoy is yellow."}],
        options={"temperature": 0, "num_predict": 800},
    )
    assert seen["model"] == "qwen2.5:7b"
    assert seen["options"]["num_ctx"] == 16384
    assert seen["options"]["temperature"] == 0
    assert seen["options"]["num_predict"] == 800
    assert observation.truncated is False


@pytest.mark.asyncio
async def test_mem0_add_that_stores_nothing_at_4096_invalidates_the_run(monkeypatch):
    monkeypatch.setattr("evals.ollama_context.loaded_context", lambda _model: 4096)
    system = Mem0System()
    system._observation = ThreadObservation()

    class Client:
        def chat(self, **kwargs):
            return {
                "message": {"content": "{}"},
                "prompt_eval_count": 4096,
            }

    client = Client()
    install_ollama_context(client, system._observation)

    class Memory:
        def add(self, *_args, **_kwargs):
            client.chat(
                model="qwen2.5:3b",
                messages=[{"role": "user", "content": "x" * 32000}],
                options={"temperature": 0},
            )
            return {"results": []}

    system.memory = Memory()
    with pytest.raises(Mem0ContextError):
        await system._add(
            "tenant",
            {
                "agent": "piper",
                "space": "only-you",
                "text": "The buoy is yellow.",
                "local_id": "yellow",
            },
        )


@pytest.mark.asyncio
async def test_mem0_add_that_fits_is_returned(monkeypatch):
    monkeypatch.setattr("evals.ollama_context.loaded_context", lambda _model: 16384)
    system = Mem0System()
    system._observation = ThreadObservation()

    class Client:
        def chat(self, **kwargs):
            return {"message": {"content": "{}"}, "prompt_eval_count": 8000}

    client = Client()
    install_ollama_context(client, system._observation)
    stored = {"results": [{"memory": "The buoy is yellow.", "event": "ADD"}]}

    class Memory:
        def add(self, *_args, **_kwargs):
            client.chat(
                model="qwen2.5:3b",
                messages=[{"role": "user", "content": "note"}],
                options={"temperature": 0},
            )
            return stored

    system.memory = Memory()
    assert (
        await system._add(
            "tenant",
            {
                "agent": "piper",
                "space": "only-you",
                "text": "The buoy is yellow.",
                "local_id": "yellow",
            },
        )
        == stored
    )


@pytest.mark.asyncio
async def test_runner_does_not_score_an_invalid_mem0_run():
    class System:
        name = "mem0"
        supports_links = False
        supports_archive = False
        configuration = {"llm_context_length": 16384}

        async def setup(self):
            return None

        async def aclose(self):
            return None

        async def run_case(self, _case):
            raise Mem0ContextError(
                "Mem0 add() stored nothing because the prompt was truncated. "
                "The run is invalid and was not scored."
            )

    result = await _run_system(
        System(),
        [{"id": "tiny", "writes": [], "queries": []}],
        1,
    )
    assert result["invalid"] is True
    assert "metrics" not in result
    assert "not scored" in result["unavailable"]


def test_abort_if_invalid_exits_and_ignores_ordinary_skips():
    with pytest.raises(SystemExit) as exc:
        abort_if_invalid(
            {"mem0": {"invalid": True, "unavailable": "prompt was truncated"}}
        )
    assert exc.value.code == 1
    abort_if_invalid({"mem0": {"unavailable": "mem0ai is not importable"}})


def test_report_run_settings_record_the_context_length():
    text = render_markdown(
        {
            "date": "2026-12-16",
            "hardware": {},
            "systems": {},
            "notes": [],
            "run_settings": run_settings(observed=16384),
        }
    )
    assert "## Run settings" in text
    assert "Ollama context length: 16384" in text
    assert "observed: 16384" in text


@pytest.mark.asyncio
async def test_runner_writes_context_length_into_the_report(monkeypatch):
    written = {}

    def write_results(_path, results):
        written["results"] = results

    class System:
        name = "wiki"
        supports_links = True
        supports_archive = False

        async def setup(self):
            return None

        async def aclose(self):
            return None

        async def run_case(self, _case):
            return {
                "queries": [],
                "links": [],
                "archived": [],
                "relations": [],
                "dream": None,
                "stored": [],
                "write_error": None,
            }

    monkeypatch.setattr("evals.run.write_results", write_results)
    monkeypatch.setattr("evals.run.ensure_ollama", lambda _model: None)
    monkeypatch.setattr(
        "evals.run.collect_hardware",
        lambda: {"llm_model": "qwen2.5:3b"},
    )
    monkeypatch.setattr("evals.run.observed_context", lambda _model: 16384)
    monkeypatch.setattr("evals.run._build", lambda _name, _embedder: System())
    monkeypatch.setattr(
        "evals.run.load_cases",
        lambda ids=None: [
            {
                "id": "tiny",
                "concern": "c",
                "source": "https://example.com",
                "writes": [],
                "queries": [],
            }
        ],
    )
    from evals.run import _async_main

    await _async_main(
        argparse.Namespace(
            systems="wiki",
            cases="",
            model="qwen2.5:3b",
            repeats=1,
            write_baseline=False,
            fail_on_regression=False,
        )
    )
    settings = written["results"]["run_settings"]
    assert settings["ollama_context_length"] == 16384
    assert settings["ollama_context_length_observed"] == 16384


@pytest.mark.asyncio
async def test_eval_llm_sends_num_ctx_for_pesto_and_wiki(monkeypatch):
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "ok"}}

    class FakeClient:
        def __init__(self, **_kwargs):
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr("evals.llm.httpx.AsyncClient", FakeClient)
    from evals.llm import ContextLockedLLM

    llm = ContextLockedLLM(base_url="http://127.0.0.1:11434/v1", model="qwen2.5:3b")
    text = await llm.generate(
        "hello",
        temperature=0,
        response_schema={"type": "OBJECT", "properties": {"a": {"type": "STRING"}}},
    )
    assert text == "ok"
    assert captured["url"].endswith("/api/chat")
    assert captured["json"]["options"]["num_ctx"] == 16384
    assert captured["json"]["options"]["temperature"] == 0
    assert captured["json"]["format"]["type"] == "object"
    assert captured["json"]["format"]["properties"]["a"]["type"] == "string"


def test_pesto_and_wiki_use_the_context_locked_client():
    import inspect

    from evals.systems import pesto, wiki

    assert "ContextLockedLLM" in inspect.getsource(pesto.PestoSystem.setup)
    assert "ContextLockedLLM" in inspect.getsource(wiki.WikiSystem.setup)
    assert "LocalLLMClient()" not in inspect.getsource(pesto.PestoSystem.setup)
    assert "LocalLLMClient()" not in inspect.getsource(wiki.WikiSystem.setup)
