"""Unit tests for LocalLLMClient (mocked httpx — no live server required)."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pesto_core.llm import LLMClient, LocalLLMClient


def _mock_httpx_client(
    content: str | None = '{"ok": true}',
    payload: dict | None = None,
) -> tuple[MagicMock, MagicMock]:
    """Return (AsyncClient constructor mock, client mock with .post recorded)."""
    if payload is None:
        payload = {"choices": [{"message": {"content": content}}]}
    response = MagicMock()
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    client = MagicMock()
    client.post = AsyncMock(return_value=response)
    constructor = MagicMock()
    constructor.return_value.__aenter__ = AsyncMock(return_value=client)
    constructor.return_value.__aexit__ = AsyncMock(return_value=False)
    return constructor, client


def _client(**kwargs) -> LocalLLMClient:
    kwargs.setdefault("base_url", "http://localhost:8000/v1")
    kwargs.setdefault("model", "llama3.1")
    return LocalLLMClient(**kwargs)


class TestLocalLLMClientConfig:
    def test_satisfies_llm_client_protocol(self) -> None:
        assert isinstance(_client(), LLMClient)

    def test_missing_base_url_raises(self, monkeypatch) -> None:
        monkeypatch.delenv("PESTO_LLM_BASE_URL", raising=False)
        with patch("pesto_core.llm.local_client.load_env_if_needed"):
            with pytest.raises(ValueError, match="PESTO_LLM_BASE_URL"):
                LocalLLMClient(model="llama3.1")

    def test_missing_model_raises(self, monkeypatch) -> None:
        monkeypatch.delenv("PESTO_LLM_MODEL", raising=False)
        with patch("pesto_core.llm.local_client.load_env_if_needed"):
            with pytest.raises(ValueError, match="PESTO_LLM_MODEL"):
                LocalLLMClient(base_url="http://localhost:8000/v1")

    async def test_env_var_fallbacks(self, monkeypatch) -> None:
        monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://envhost:1234/v1")
        monkeypatch.setenv("PESTO_LLM_MODEL", "env-model")
        monkeypatch.setenv("PESTO_LLM_API_KEY", "env-key")
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            out = await LocalLLMClient().generate("hello")
        assert out == '{"ok": true}'
        call = http.post.call_args
        assert call.args[0] == "http://envhost:1234/v1/chat/completions"
        assert call.kwargs["json"]["model"] == "env-model"
        assert call.kwargs["headers"]["Authorization"] == "Bearer env-key"


class TestLocalLLMClientGenerate:
    async def test_posts_prompt_and_returns_content(self) -> None:
        constructor, http = _mock_httpx_client(content="generated text")
        with patch("httpx.AsyncClient", constructor):
            out = await _client().generate("hello")
        assert out == "generated text"
        call = http.post.call_args
        assert call.args[0] == "http://localhost:8000/v1/chat/completions"
        assert call.kwargs["json"]["messages"] == [{"role": "user", "content": "hello"}]

    async def test_trailing_slash_in_base_url_is_stripped(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client(base_url="http://localhost:8000/v1/").generate("hi")
        call = http.post.call_args
        assert call.args[0] == "http://localhost:8000/v1/chat/completions"

    async def test_ollama_port_uses_native_format_schema(self) -> None:
        schema = {"type": "OBJECT", "properties": {"field": {"type": "STRING"}}}
        constructor, http = _mock_httpx_client(
            payload={"message": {"content": '{"field": "work"}'}}
        )
        with patch("httpx.AsyncClient", constructor):
            out = await _client(base_url="http://localhost:11434/v1").generate(
                "hi", temperature=0, response_schema=schema
            )
        assert out == '{"field": "work"}'
        call = http.post.call_args
        assert call.args[0] == "http://localhost:11434/api/chat"
        body = call.kwargs["json"]
        assert body["stream"] is False
        assert body["format"] == {
            "type": "object",
            "properties": {"field": {"type": "string"}},
        }
        assert body["options"]["temperature"] == 0
        assert "response_format" not in body

    async def test_no_api_key_sends_no_auth_header(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello")
        assert "Authorization" not in http.post.call_args.kwargs["headers"]

    async def test_api_key_sent_as_bearer_token(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client(api_key="secret").generate("hello")
        headers = http.post.call_args.kwargs["headers"]
        assert headers["Authorization"] == "Bearer secret"

    async def test_temperature_omitted_by_default(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello")
        body = http.post.call_args.kwargs["json"]
        assert "temperature" not in body
        assert "response_format" not in body

    async def test_temperature_forwarded(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello", temperature=0.0)
        assert http.post.call_args.kwargs["json"]["temperature"] == 0.0

    async def test_model_override_passed_through(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello", model="qwen2.5")
        assert http.post.call_args.kwargs["json"]["model"] == "qwen2.5"

    async def test_response_schema_sent_as_json_schema_format(self) -> None:
        schema = {
            "type": "object",
            "properties": {"goals": {"type": "array", "items": {"type": "string"}}},
            "required": ["goals"],
        }
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello", response_schema=schema)
        fmt = http.post.call_args.kwargs["json"]["response_format"]
        assert fmt["type"] == "json_schema"
        assert fmt["json_schema"]["schema"] == schema

    async def test_gemini_style_schema_types_are_lowercased(self) -> None:
        gemini_schema = {
            "type": "OBJECT",
            "properties": {"goals": {"type": "ARRAY", "items": {"type": "STRING"}}},
            "required": ["goals"],
        }
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello", response_schema=gemini_schema)
        sent = http.post.call_args.kwargs["json"]["response_format"]["json_schema"]
        assert sent["schema"] == {
            "type": "object",
            "properties": {"goals": {"type": "array", "items": {"type": "string"}}},
            "required": ["goals"],
        }

    async def test_payload_is_json_serializable(self) -> None:
        constructor, http = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client().generate("hello", response_schema={"type": "OBJECT"})
        json.dumps(http.post.call_args.kwargs["json"])

    async def test_empty_content_raises(self) -> None:
        constructor, _ = _mock_httpx_client(content="")
        with patch("httpx.AsyncClient", constructor):
            with pytest.raises(RuntimeError, match="no text"):
                await _client().generate("hello")

    async def test_unexpected_response_shape_raises(self) -> None:
        constructor, _ = _mock_httpx_client(payload={"error": "boom"})
        with patch("httpx.AsyncClient", constructor):
            with pytest.raises(RuntimeError, match="unexpected response shape"):
                await _client().generate("hello")

    async def test_http_error_propagates(self) -> None:
        constructor, http = _mock_httpx_client()
        response = http.post.return_value
        response.raise_for_status.side_effect = RuntimeError("503")
        with patch("httpx.AsyncClient", constructor):
            with pytest.raises(RuntimeError, match="503"):
                await _client().generate("hello")

    async def test_timeout_passed_to_httpx_client(self) -> None:
        constructor, _ = _mock_httpx_client()
        with patch("httpx.AsyncClient", constructor):
            await _client(timeout=7.5).generate("hello")
        assert constructor.call_args.kwargs["timeout"] == 7.5
