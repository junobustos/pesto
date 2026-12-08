"""Unit tests for GeminiClient generation config (determinism controls)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pesto_core.llm import GeminiClient


def _mock_genai_client(response_text: str = '{"ok": true}') -> MagicMock:
    client = MagicMock()
    client.aio.models.generate_content = AsyncMock(
        return_value=SimpleNamespace(text=response_text)
    )
    return client


class TestGeminiClientGenerationConfig:
    async def test_no_config_kwargs_sends_no_generation_config(self) -> None:
        mock_client = _mock_genai_client()
        with patch("google.genai.Client", return_value=mock_client):
            client = GeminiClient(api_key="test-key")
            out = await client.generate("hello")
        assert out == '{"ok": true}'
        call = mock_client.aio.models.generate_content.call_args
        assert call.kwargs.get("config") is None

    async def test_temperature_forwarded_in_config(self) -> None:
        mock_client = _mock_genai_client()
        with patch("google.genai.Client", return_value=mock_client):
            client = GeminiClient(api_key="test-key")
            await client.generate("hello", temperature=0.0)
        config = mock_client.aio.models.generate_content.call_args.kwargs["config"]
        assert config.temperature == 0.0

    async def test_response_schema_sets_json_mime_and_schema(self) -> None:
        schema = {
            "type": "OBJECT",
            "properties": {"goals": {"type": "ARRAY", "items": {"type": "STRING"}}},
            "required": ["goals"],
        }
        mock_client = _mock_genai_client()
        with patch("google.genai.Client", return_value=mock_client):
            client = GeminiClient(api_key="test-key")
            await client.generate("hello", temperature=0.0, response_schema=schema)
        config = mock_client.aio.models.generate_content.call_args.kwargs["config"]
        assert config.response_mime_type == "application/json"
        assert config.response_schema == schema
        assert config.temperature == 0.0

    async def test_model_override_passed_through(self) -> None:
        mock_client = _mock_genai_client()
        with patch("google.genai.Client", return_value=mock_client):
            client = GeminiClient(api_key="test-key")
            await client.generate("hello", model="gemini-2.5-flash")
        call = mock_client.aio.models.generate_content.call_args
        assert call.kwargs["model"] == "gemini-2.5-flash"

    async def test_empty_response_raises(self) -> None:
        mock_client = _mock_genai_client(response_text="")
        with patch("google.genai.Client", return_value=mock_client):
            client = GeminiClient(api_key="test-key")
            with pytest.raises(RuntimeError):
                await client.generate("hello", temperature=0.0)
