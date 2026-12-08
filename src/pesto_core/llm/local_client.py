"""Local LLM client for OpenAI-compatible inference servers.

Works with any server that exposes the OpenAI-style /v1/chat/completions
endpoint: Ollama (http://localhost:11434/v1), vLLM
(http://localhost:8000/v1), llama.cpp with --port 8081
(http://localhost:8081/v1), LM Studio (http://localhost:1234/v1).

Configure via constructor args or environment variables:
PESTO_LLM_BASE_URL, PESTO_LLM_MODEL, PESTO_LLM_API_KEY (optional —
most local servers need no key).
"""

import os
from urllib.parse import urlparse

import httpx

from ._env import load_env_if_needed


def _is_ollama(base_url: str) -> bool:
    """True for the Ollama server, which honors a native ``format`` schema.

    The OpenAI-compatible ``/v1`` route on the same port often ignores
    json_schema for small models. Port 11434 and a host named ollama select
    ``POST /api/chat`` with ``format`` set to the schema.
    """
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    return host == "ollama" or host.endswith(".ollama") or parsed.port == 11434


def _ollama_origin(base_url: str) -> str:
    parsed = urlparse(base_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _normalize_schema(schema: object) -> object:
    """Lowercase Gemini-style type names ("OBJECT") to JSON Schema ("object").

    Callers built their response schemas for Gemini, which spells type names
    in uppercase; OpenAI-compatible servers reject those. Everything else
    passes through unchanged, so plain JSON Schema is a no-op.
    """
    if isinstance(schema, dict):
        return {
            key: (
                value.lower()
                if key == "type" and isinstance(value, str)
                else _normalize_schema(value)
            )
            for key, value in schema.items()
        }
    if isinstance(schema, list):
        return [_normalize_schema(item) for item in schema]
    return schema


class LocalLLMClient:
    """LLM client for OpenAI-compatible local inference servers.

    Requires a base_url and model (args or PESTO_LLM_BASE_URL /
    PESTO_LLM_MODEL). An api_key (arg or PESTO_LLM_API_KEY) is optional
    and sent as a Bearer token only when provided.
    """

    DEFAULT_TIMEOUT = 120.0

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
    ) -> None:
        if base_url is None or model is None or api_key is None:
            load_env_if_needed()
        base_url = base_url or os.environ.get("PESTO_LLM_BASE_URL")
        if not base_url:
            raise ValueError(
                "Local LLM base URL required. Set PESTO_LLM_BASE_URL in the "
                "environment or pass base_url=... — e.g. Ollama "
                "http://localhost:11434/v1, vLLM "
                "http://localhost:8000/v1, llama.cpp with --port 8081 "
                "http://localhost:8081/v1, LM Studio http://localhost:1234/v1."
            )
        model = model or os.environ.get("PESTO_LLM_MODEL")
        if not model:
            raise ValueError(
                "Local LLM model name required. Set PESTO_LLM_MODEL in the "
                "environment or pass model=... (the name your server loaded, "
                'e.g. "llama3.1").'
            )
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key or os.environ.get("PESTO_LLM_API_KEY")
        self._timeout = (
            timeout
            if timeout is not None
            else float(os.environ.get("PESTO_LLM_TIMEOUT", self.DEFAULT_TIMEOUT))
        )
        if self._timeout <= 0:
            raise ValueError("PESTO_LLM_TIMEOUT must be positive")

    async def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        response_schema: dict | None = None,
    ) -> str:
        """Generate text via POST {base_url}/chat/completions.

        A response_schema is forwarded as OpenAI-style structured output
        (response_format type json_schema), constraining the response.
        """
        payload: dict = {
            "model": model or self._model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if temperature is not None:
            payload["temperature"] = temperature
        schema = (
            _normalize_schema(response_schema) if response_schema is not None else None
        )
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if _is_ollama(self._base_url):
            ollama_payload: dict = {
                "model": payload["model"],
                "messages": payload["messages"],
                "stream": False,
            }
            if temperature is not None:
                ollama_payload["options"] = {"temperature": temperature}
            if schema is not None:
                ollama_payload["format"] = schema
            url = f"{_ollama_origin(self._base_url)}/api/chat"
            body = ollama_payload
        else:
            if schema is not None:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "response", "schema": schema},
                }
            url = f"{self._base_url}/chat/completions"
            body = payload
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(url, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
        try:
            if _is_ollama(self._base_url):
                text = data["message"]["content"]
            else:
                text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(
                f"Local LLM returned an unexpected response shape: {data!r}"
            ) from exc
        if not text:
            raise RuntimeError(
                "Local LLM returned no text. Check that the model is loaded "
                "on the server and supports the requested response_format."
            )
        return text
