"""Eval chat client. Same calls as the product client, with num_ctx pinned.

``LocalLLMClient`` does not take runner options, and the product sources
stay unchanged. Pesto and the wiki use this subclass so every Ollama
request carries the same 16384-token window Mem0 sends.
"""

from __future__ import annotations

import httpx

from evals.ollama_context import CONTEXT_LENGTH
from pesto_core.llm.local_client import (
    LocalLLMClient,
    _is_ollama,
    _normalize_schema,
    _ollama_origin,
)


class ContextLockedLLM(LocalLLMClient):
    async def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        response_schema: dict | None = None,
    ) -> str:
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
            options: dict = {"num_ctx": CONTEXT_LENGTH}
            if temperature is not None:
                options["temperature"] = temperature
            body: dict = {
                "model": payload["model"],
                "messages": payload["messages"],
                "stream": False,
                "options": options,
            }
            if schema is not None:
                body["format"] = schema
            url = f"{_ollama_origin(self._base_url)}/api/chat"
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
