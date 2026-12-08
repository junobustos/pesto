"""Unit tests for LLM provider resolution and client creation."""

from unittest.mock import patch

import pytest

from pesto_core.llm import (
    GeminiClient,
    LocalLLMClient,
    create_llm_client,
    resolve_llm_provider,
)

_LLM_ENV = ("PESTO_LLM_PROVIDER", "PESTO_LLM_BASE_URL", "PESTO_LLM_MODEL")


@pytest.fixture(autouse=True)
def _clean_llm_env(monkeypatch):
    """Isolate provider resolution from the developer's real env and .env."""
    for var in _LLM_ENV:
        monkeypatch.delenv(var, raising=False)
    with patch("pesto_core.llm.factory.load_env_if_needed"):
        yield monkeypatch


class TestResolveLLMProvider:
    def test_defaults_to_local_even_with_cloud_key(self, monkeypatch) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "unused-test-key")
        assert resolve_llm_provider() == "local"

    def test_base_url_infers_local(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://localhost:8000/v1")
        assert resolve_llm_provider() == "local"

    def test_explicit_gemini_wins_over_base_url(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://localhost:8000/v1")
        monkeypatch.setenv("PESTO_LLM_PROVIDER", "gemini")
        assert resolve_llm_provider() == "gemini"

    def test_explicit_local(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_PROVIDER", "local")
        assert resolve_llm_provider() == "local"

    def test_provider_is_case_insensitive(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_PROVIDER", " Local ")
        assert resolve_llm_provider() == "local"

    def test_unknown_provider_raises(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_PROVIDER", "openai")
        with pytest.raises(ValueError, match="PESTO_LLM_PROVIDER"):
            resolve_llm_provider()


class TestCreateLLMClient:
    def test_gemini_when_explicitly_selected(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_PROVIDER", "gemini")
        client = create_llm_client(gemini_api_key="k", gemini_model="gemini-x")
        assert isinstance(client, GeminiClient)

    def test_local_when_base_url_set(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://localhost:8000/v1")
        monkeypatch.setenv("PESTO_LLM_MODEL", "llama3.1")
        with patch("pesto_core.llm.local_client.load_env_if_needed"):
            client = create_llm_client(gemini_api_key="k")
        assert isinstance(client, LocalLLMClient)

    def test_gemini_args_do_not_leak_into_local(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://localhost:8000/v1")
        monkeypatch.setenv("PESTO_LLM_MODEL", "llama3.1")
        with patch("pesto_core.llm.local_client.load_env_if_needed"):
            client = create_llm_client(
                gemini_api_key="k", gemini_model="gemini-3-flash-preview"
            )
        assert client._model == "llama3.1"

    def test_local_without_config_fails_fast(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_PROVIDER", "local")
        with patch("pesto_core.llm.local_client.load_env_if_needed"):
            with pytest.raises(ValueError, match="PESTO_LLM_BASE_URL"):
                create_llm_client(gemini_api_key="k")
